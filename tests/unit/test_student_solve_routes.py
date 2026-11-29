"""
tests/unit/test_student_solve_routes.py — the Phase 4b endpoints and worker.

  POST   /api/v1/student/sources/<id>/solve
  GET    /api/v1/student/sources/<id>/solve/status
  GET    /api/v1/student/solutions
  GET    /api/v1/student/solutions/<id>
  DELETE /api/v1/student/solutions/<id>

plus workers.student_tasks.solve_problem, where the two behaviours worth
pinning are that an *unverified* solution is still stored and reported `done`
(losing it would defeat the point of §8.5), and that a model which declines on
a blurry photo does not burn the retry budget on a photo that will not change.
"""

import json
from unittest.mock import MagicMock, patch

import pytest

AUTH = {"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}


@pytest.fixture
def cursor():
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    cur.rowcount = 1
    return cur


@pytest.fixture
def student_cursor(cursor):
    with patch("blueprints.student.student_cursor") as sc:
        sc.return_value.__enter__.return_value = cursor
        sc.return_value.__exit__.return_value = False
        yield sc


def _statements(cursor):
    return " ".join(str(c) for c in cursor.execute.call_args_list)


SOLUTION_ROW = (
    "sol-1",
    "src-1",
    "x^2 - 5x + 6 = 0",
    [
        {"explain": "Factor", "expression": "factor(x**2-5*x+6)", "result": "(x-3)*(x-2)",
         "verified": True},
        {"explain": "Solve", "expression": "solve(x**2-5*x+6, x)", "result": "[2, 3]",
         "verified": True},
    ],
    "[2, 3]",
    "x = 2 or x = 3",
    True,
    "sympy",
    False,
    2,
    2,
    None,
    None,
)


class TestStartSolve:
    def test_a_problem_source_queues_a_job(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [
            ("problem", "uploaded"),  # the source
            None,  # no job in flight
            (1,),  # one page present
            ("job-1",),  # the inserted job
        ]
        with patch("workers.student_tasks.solve_problem") as task, patch(
            "blueprints.student.usage.check_allowance"
        ):
            task.delay = MagicMock()
            resp = client.post("/api/v1/student/sources/src-1/solve", headers=AUTH)

        assert resp.status_code == 202
        assert resp.get_json()["job_id"] == "job-1"
        assert "'solve'" in _statements(cursor)

    def test_a_page_source_is_refused(self, client, student_cursor, cursor):
        """Solving a 20-page lecture scan would read one arbitrary page.

        Refusing is better than charging for a page and returning a solution to
        whatever happened to be on it.
        """
        cursor.fetchone.return_value = ("page", "ready")
        resp = client.post("/api/v1/student/sources/src-1/solve", headers=AUTH)
        assert resp.status_code == 409
        assert "mode" in resp.get_json()["error"].lower()

    def test_a_missing_source_is_a_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        resp = client.post("/api/v1/student/sources/nope/solve", headers=AUTH)
        assert resp.status_code == 404

    def test_a_double_tap_joins_the_job_in_flight(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("problem", "solving"), ("job-running", "running", False)]
        resp = client.post("/api/v1/student/sources/src-1/solve", headers=AUTH)
        assert resp.status_code == 202
        assert resp.get_json()["job_id"] == "job-running"
        assert "INSERT INTO student_jobs" not in _statements(cursor)

    def test_no_photo_yet_is_refused(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("problem", "uploaded"), None, (0,)]
        resp = client.post("/api/v1/student/sources/src-1/solve", headers=AUTH)
        assert resp.status_code == 409
        assert "photo" in resp.get_json()["error"].lower()

    def test_the_page_limit_is_reported_as_429(self, client, student_cursor, cursor):
        from services.student import usage

        cursor.fetchone.side_effect = [("problem", "uploaded"), None, (1,)]
        with patch(
            "blueprints.student.usage.check_allowance",
            side_effect=usage.UsageLimitExceeded("Daily limit reached", scope="daily", limit=30, used=30),
        ):
            resp = client.post("/api/v1/student/sources/src-1/solve", headers=AUTH)
        assert resp.status_code == 429
        assert resp.get_json()["scope"] == "daily"

    def test_authentication_is_required(self, client):
        assert client.post("/api/v1/student/sources/src-1/solve").status_code in (401, 403)


class TestSolveStatus:
    def test_a_finished_solve_reports_its_solution_id(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("src-1",), ("done", None, False), ("sol-1", True, 2, 2)]
        body = client.get("/api/v1/student/sources/src-1/solve/status", headers=AUTH).get_json()
        assert body == {
            "status": "done",
            "error": None,
            "stalled": False,
            "solution_id": "sol-1",
            "verified": True,
            "steps_verified": 2,
            "steps_total": 2,
        }

    def test_a_failed_solve_reports_the_reason(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [
            ("src-1",),
            ("failed", "The photo is too blurry to read the numbers", False),
            None,
        ]
        body = client.get("/api/v1/student/sources/src-1/solve/status", headers=AUTH).get_json()
        assert body["status"] == "failed"
        assert "blurry" in body["error"]
        assert body["solution_id"] is None

    def test_a_missing_source_is_a_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert (
            client.get("/api/v1/student/sources/nope/solve/status", headers=AUTH).status_code == 404
        )


class TestReadSolutions:
    def test_a_solution_comes_back_with_its_steps_and_verdict(
        self, client, student_cursor, cursor
    ):
        cursor.fetchone.return_value = SOLUTION_ROW
        body = client.get("/api/v1/student/solutions/sol-1", headers=AUTH).get_json()
        assert body["verified"] is True
        assert body["steps_verified"] == 2
        assert body["computed_answer"] == "[2, 3]"
        assert body["steps"][0]["result"] == "(x-3)*(x-2)"

    def test_the_model_s_own_answer_is_returned_too(self, client, student_cursor, cursor):
        """So a correction notice can be checked rather than taken on trust."""
        cursor.fetchone.return_value = SOLUTION_ROW
        body = client.get("/api/v1/student/solutions/sol-1", headers=AUTH).get_json()
        assert body["ai_answer"] == "x = 2 or x = 3"

    def test_steps_stored_as_a_string_are_still_decoded(self, client, student_cursor, cursor):
        row = list(SOLUTION_ROW)
        row[3] = json.dumps(SOLUTION_ROW[3])
        cursor.fetchone.return_value = tuple(row)
        body = client.get("/api/v1/student/solutions/sol-1", headers=AUTH).get_json()
        assert body["steps"][1]["explain"] == "Solve"

    def test_unreadable_steps_do_not_break_the_screen(self, client, student_cursor, cursor):
        row = list(SOLUTION_ROW)
        row[3] = "{not json"
        cursor.fetchone.return_value = tuple(row)
        resp = client.get("/api/v1/student/solutions/sol-1", headers=AUTH)
        assert resp.status_code == 200
        assert resp.get_json()["steps"] == []

    def test_a_missing_solution_is_a_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert client.get("/api/v1/student/solutions/nope", headers=AUTH).status_code == 404

    def test_the_list_is_newest_first_and_capped(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = [SOLUTION_ROW]
        resp = client.get("/api/v1/student/solutions?limit=99999", headers=AUTH)
        assert resp.status_code == 200
        assert len(resp.get_json()["solutions"]) == 1
        assert "ORDER BY created_at DESC" in _statements(cursor)
        assert cursor.execute.call_args_list[-1][0][1] == (50,)

    def test_a_nonsense_limit_falls_back_to_the_default(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = []
        client.get("/api/v1/student/solutions?limit=banana", headers=AUTH)
        assert cursor.execute.call_args_list[-1][0][1] == (20,)

    def test_a_solution_can_be_deleted(self, client, student_cursor, cursor):
        cursor.rowcount = 1
        resp = client.delete("/api/v1/student/solutions/sol-1", headers=AUTH)
        assert resp.status_code == 200
        assert "DELETE FROM student_solutions" in _statements(cursor)

    def test_deleting_a_missing_solution_is_a_404(self, client, student_cursor, cursor):
        cursor.rowcount = 0
        assert client.delete("/api/v1/student/solutions/nope", headers=AUTH).status_code == 404


class TestSolveWorker:
    """The worker, with storage and the provider mocked."""

    @pytest.fixture
    def worker_cursor(self):
        cur = MagicMock()
        cur.fetchone.return_value = ("page-1", "students/stu-1/1.jpg")
        with patch("workers.student_tasks.student_cursor") as sc:
            sc.return_value.__enter__.return_value = cur
            sc.return_value.__exit__.return_value = False
            yield cur

    def _run(self, proposed, worker_cursor):
        from workers import student_tasks

        with patch("core.storage.download_student_file", return_value=b"jpeg-bytes"), patch(
            "workers.student_tasks.usage.check_allowance"
        ), patch("workers.student_tasks.usage.record_pages"), patch.object(
            student_tasks.provider,
            "solve_problem",
            return_value=(proposed, {"provider": "gemini", "model": "flash", "tokens_in": 10,
                                     "tokens_out": 20}),
        ):
            return student_tasks.solve_problem.run("stu-1", "src-1", "job-1")

    def test_a_verified_solution_is_stored(self, worker_cursor):
        worker_cursor.fetchone.side_effect = [
            ("page-1", "students/stu-1/1.jpg"),
            ("sol-1",),
        ]
        result = self._run(
            {
                "problem": "x^2 - 5x + 6 = 0",
                "problem_latex": None,
                "steps": [{"explain": "Solve", "expression": "solve(x**2 - 5*x + 6, x)"}],
                "final_answer": "x = 2 or x = 3",
                "cannot_solve": None,
            },
            worker_cursor,
        )
        assert result["ok"] is True
        assert result["verified"] is True
        statements = " ".join(str(c) for c in worker_cursor.execute.call_args_list)
        assert "INSERT INTO student_solutions" in statements

    def test_an_unverified_solution_is_still_stored_and_the_job_is_done(self, worker_cursor):
        """Spec §8.5: unverifiable comes back labelled, not thrown away.

        Treating it as a failure would either hide the solution or lose it, and
        the student would learn nothing about which step was the problem.
        """
        worker_cursor.fetchone.side_effect = [
            ("page-1", "students/stu-1/1.jpg"),
            ("sol-2",),
        ]
        result = self._run(
            {
                "problem": "Something unusual",
                "problem_latex": None,
                "steps": [{"explain": "Hand-wave", "expression": "obviously four"}],
                "final_answer": "4",
                "cannot_solve": None,
            },
            worker_cursor,
        )
        assert result["ok"] is True
        assert result["verified"] is False
        statements = " ".join(str(c) for c in worker_cursor.execute.call_args_list)
        assert "INSERT INTO student_solutions" in statements
        assert "'done'" in statements or "status = %s" in statements

    def test_a_blurry_photo_fails_without_burning_the_retry_budget(self, worker_cursor):
        """A photo does not get sharper on the second attempt."""
        result = self._run(
            {
                "problem": None,
                "problem_latex": None,
                "steps": [],
                "final_answer": None,
                "cannot_solve": "The photo is too dark to read the numbers",
            },
            worker_cursor,
        )
        assert result["ok"] is False
        assert result["cannot_solve"] is True
        statements = " ".join(str(c) for c in worker_cursor.execute.call_args_list)
        assert "INSERT INTO student_solutions" not in statements

    def test_a_source_with_no_page_fails_cleanly(self, worker_cursor):
        from workers import student_tasks

        worker_cursor.fetchone.return_value = None
        result = student_tasks.solve_problem.run("stu-1", "src-1", "job-1")
        assert result["ok"] is False
        assert result["error"] == "no page"
