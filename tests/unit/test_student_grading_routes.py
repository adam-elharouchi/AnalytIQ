"""
tests/unit/test_student_grading_routes.py — the Phase 4c endpoints.

  POST /api/v1/student/exercises/<id>/attempt   (short answers now marked)
  POST /api/v1/student/attempts/<id>/mark       (anything saved unmarked)
  GET  /api/v1/student/attempts/unmarked

The behaviours worth pinning are the ones about *not losing a student's work*.
A refused marking, a model outage and a daily cap all leave the answer saved
and unmarked, which is a state the product already supports — scoring any of
them zero would tell a student they were wrong when nobody looked.
"""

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


# type, correct_answer, tolerance, options, rubric, explanation, prompt, rubric_points
SHORT_EXERCISE = (
    "short",
    None,
    None,
    None,
    "- Mentions discounting\n- Names the rate",
    "NPV discounts at the required return.",
    "Explain what NPV does.",
    ["Mentions discounting", "Names the rate"],
)

GOOD_CLAIMS = [
    {"point_index": 0, "met": True, "evidence": "discounts the cash flows"},
    {"point_index": 1, "met": True, "evidence": "at the required rate of return"},
]

ANSWER = "It discounts the cash flows at the required rate of return."


class TestSubmitShortAnswer:
    def test_a_short_answer_is_marked_and_the_points_come_back(
        self, client, student_cursor, cursor
    ):
        cursor.fetchone.side_effect = [SHORT_EXERCISE, ("attempt-1",)]
        with patch("blueprints.student.usage.check_grading_allowance"), patch(
            "blueprints.student.usage.record_grading"
        ), patch("services.student.provider.grade_answer", return_value=(GOOD_CLAIMS, {})):
            resp = client.post(
                "/api/v1/student/exercises/ex-1/attempt",
                json={"answer": ANSWER},
                headers=AUTH,
            )

        body = resp.get_json()
        assert resp.status_code == 200
        assert body["score"] == 1.0
        assert body["graded_by"] == "ai"
        assert len(body["criteria"]) == 2
        assert body["criteria"][0]["evidence"] == "discounts the cash flows"

    def test_an_empty_answer_is_marked_in_code_with_no_model_call(
        self, client, student_cursor, cursor
    ):
        """Free, and the commonest case worth not paying for."""
        cursor.fetchone.side_effect = [SHORT_EXERCISE, ("attempt-1",)]
        with patch("services.student.provider.grade_answer") as called, patch(
            "blueprints.student.usage.record_grading"
        ):
            resp = client.post(
                "/api/v1/student/exercises/ex-1/attempt", json={"answer": "   "}, headers=AUTH
            )
        assert resp.get_json()["score"] == 0.0
        assert resp.get_json()["graded_by"] == "code"
        called.assert_not_called()

    def test_a_model_outage_leaves_the_answer_saved_and_unmarked(
        self, client, student_cursor, cursor
    ):
        """An outage is not a wrong answer and must not score zero."""
        from services.student import provider

        cursor.fetchone.side_effect = [SHORT_EXERCISE, ("attempt-1",)]
        with patch("blueprints.student.usage.check_grading_allowance"), patch(
            "services.student.provider.grade_answer",
            side_effect=provider.ProviderUnavailable("every model failed"),
        ):
            resp = client.post(
                "/api/v1/student/exercises/ex-1/attempt", json={"answer": ANSWER}, headers=AUTH
            )

        body = resp.get_json()
        assert resp.status_code == 200
        assert body["score"] is None
        assert body["pending"] is True
        assert "saved" in body["feedback"].lower()
        assert "INSERT INTO student_attempts" in _statements(cursor)

    def test_the_daily_cap_leaves_the_answer_saved_and_unmarked(
        self, client, student_cursor, cursor
    ):
        from services.student import usage

        cursor.fetchone.side_effect = [SHORT_EXERCISE, ("attempt-1",)]
        with patch(
            "blueprints.student.usage.check_grading_allowance",
            side_effect=usage.UsageLimitExceeded(
                "Over your daily limit of 40.", scope="grading", limit=40, used=40
            ),
        ):
            resp = client.post(
                "/api/v1/student/exercises/ex-1/attempt", json={"answer": ANSWER}, headers=AUTH
            )

        body = resp.get_json()
        assert resp.status_code == 200  # not an error: the answer is saved
        assert body["score"] is None
        assert body["pending"] is True
        assert body["limit_reached"] is True

    def test_only_a_real_model_call_consumes_allowance(self, client, student_cursor, cursor):
        """A deterministic zero and a refused marking are both free."""
        cursor.fetchone.side_effect = [SHORT_EXERCISE, ("attempt-1",)]
        with patch("blueprints.student.usage.record_grading") as recorded:
            client.post(
                "/api/v1/student/exercises/ex-1/attempt", json={"answer": ""}, headers=AUTH
            )
        recorded.assert_not_called()

    def test_a_question_with_no_marking_points_says_so(self, client, student_cursor, cursor):
        bare = list(SHORT_EXERCISE)
        bare[4], bare[7] = None, None
        cursor.fetchone.side_effect = [tuple(bare), ("attempt-1",)]
        with patch("blueprints.student.usage.check_grading_allowance"), patch(
            "services.student.provider.grade_answer"
        ) as called:
            resp = client.post(
                "/api/v1/student/exercises/ex-1/attempt", json={"answer": ANSWER}, headers=AUTH
            )
        assert resp.get_json()["pending"] is True
        called.assert_not_called()

    def test_mcq_still_needs_no_model_call(self, client, student_cursor, cursor):
        """Phase 4's guarantee must survive Phase 4c."""
        mcq = ("mcq", "Blue", None, ["Red", "Blue"], None, "Because.", "Pick one.", None)
        cursor.fetchone.side_effect = [mcq, ("attempt-1",)]
        with patch("services.student.provider.grade_answer") as called:
            resp = client.post(
                "/api/v1/student/exercises/ex-1/attempt", json={"answer": "Blue"}, headers=AUTH
            )
        assert resp.get_json()["correct"] is True
        assert resp.get_json()["graded_by"] == "code"
        called.assert_not_called()

    def test_an_answer_is_required(self, client, student_cursor, cursor):
        assert (
            client.post("/api/v1/student/exercises/ex-1/attempt", json={}, headers=AUTH).status_code
            == 400
        )

    def test_a_missing_exercise_is_a_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert (
            client.post(
                "/api/v1/student/exercises/nope/attempt", json={"answer": "x"}, headers=AUTH
            ).status_code
            == 404
        )


class TestMarkLater:
    # answer, score, exercise_id, type, rubric, rubric_points, prompt, explanation
    UNMARKED = (ANSWER, None, "ex-1", "short", SHORT_EXERCISE[4], SHORT_EXERCISE[7],
                "Explain NPV.", "Because.")

    def test_an_attempt_saved_unmarked_can_be_marked_later(
        self, client, student_cursor, cursor
    ):
        """Every short answer submitted before Phase 4c is in this state."""
        cursor.fetchone.return_value = self.UNMARKED
        cursor.rowcount = 1
        with patch("blueprints.student.usage.check_grading_allowance"), patch(
            "blueprints.student.usage.record_grading"
        ), patch("services.student.provider.grade_answer", return_value=(GOOD_CLAIMS, {})):
            resp = client.post("/api/v1/student/attempts/a-1/mark", headers=AUTH)

        assert resp.status_code == 200
        assert resp.get_json()["score"] == 1.0
        assert "UPDATE student_attempts" in _statements(cursor)

    def test_an_already_marked_attempt_is_refused(self, client, student_cursor, cursor):
        row = list(self.UNMARKED)
        row[1] = 0.5
        cursor.fetchone.return_value = tuple(row)
        resp = client.post("/api/v1/student/attempts/a-1/mark", headers=AUTH)
        assert resp.status_code == 409

    def test_a_concurrent_mark_does_not_double_count(self, client, student_cursor, cursor):
        """The UPDATE is guarded on score IS NULL; zero rows means someone won."""
        cursor.fetchone.return_value = self.UNMARKED
        cursor.rowcount = 0
        with patch("blueprints.student.usage.check_grading_allowance"), patch(
            "blueprints.student.usage.record_grading"
        ) as recorded, patch(
            "services.student.provider.grade_answer", return_value=(GOOD_CLAIMS, {})
        ):
            resp = client.post("/api/v1/student/attempts/a-1/mark", headers=AUTH)
        assert resp.status_code == 409
        recorded.assert_not_called()

    def test_an_mcq_attempt_is_not_marked_this_way(self, client, student_cursor, cursor):
        row = list(self.UNMARKED)
        row[3] = "mcq"
        cursor.fetchone.return_value = tuple(row)
        assert client.post("/api/v1/student/attempts/a-1/mark", headers=AUTH).status_code == 409

    def test_the_cap_is_a_429_here_rather_than_a_silent_save(
        self, client, student_cursor, cursor
    ):
        """Different from submit: the answer is already saved, so say no."""
        from services.student import usage

        cursor.fetchone.return_value = self.UNMARKED
        with patch(
            "blueprints.student.usage.check_grading_allowance",
            side_effect=usage.UsageLimitExceeded("Over.", scope="grading", limit=40, used=40),
        ):
            resp = client.post("/api/v1/student/attempts/a-1/mark", headers=AUTH)
        assert resp.status_code == 429
        assert resp.get_json()["scope"] == "grading"

    def test_a_missing_attempt_is_a_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert client.post("/api/v1/student/attempts/nope/mark", headers=AUTH).status_code == 404

    def test_the_unmarked_list_is_oldest_first(self, client, student_cursor, cursor):
        import datetime

        cursor.fetchall.return_value = [
            ("a-1", "An answer", datetime.datetime(2026, 11, 1, 9, 0), "Explain NPV.")
        ]
        body = client.get("/api/v1/student/attempts/unmarked", headers=AUTH).get_json()
        assert body["attempts"][0]["id"] == "a-1"
        assert "ORDER BY a.created_at" in _statements(cursor)
        assert "a.score IS NULL" in _statements(cursor)

    def test_authentication_is_required(self, client):
        assert client.post("/api/v1/student/attempts/a-1/mark").status_code in (401, 403)
        assert client.get("/api/v1/student/attempts/unmarked").status_code in (401, 403)
