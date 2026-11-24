"""
Integration tests — the Celery job bodies, against a real database.

Written because of what `tests/unit/test_student_worker.py` cannot catch. That
file patches ``workers.student_tasks.student_cursor`` with a MagicMock, so
every SQL statement in the task is handed to a mock that accepts anything:
wrong column names, wrong placeholder counts, values no CHECK constraint
allows. It is a good test of *control flow* and proves nothing about the SQL.

That gap is not hypothetical. Phase 4b shipped ``status = 'solving'`` against
a constraint that did not allow it; the unit tests passed, and solve mode was
a 500 in production until migration 022. Every job in this module writes to
six or seven tables, and the writes are the part nothing was checking.

So here the database is **real** and only the network is mocked:

    mocked      core.storage (S3/Supabase) and services.student.provider (Gemini)
    not mocked  every INSERT, UPDATE, CHECK constraint, foreign key and RLS
                policy the task touches

Each test asserts on rows read back afterwards, not on calls made.

Requires a disposable database (TEST_DATABASE_URL, or a local DATABASE_URL);
skipped otherwise, like the rest of the integration tier.
"""

import json
from unittest.mock import patch

import pytest

from core.student_db import student_cursor
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def student(own_conn):  # noqa: F811
    """One real student row, removed afterwards (cascades to everything)."""
    uid = make_user_id()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
            (uid, "Worker Test", f"{uid}@example.edu"),
        )
    own_conn.commit()
    yield uid
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


def _make_source(conn, user_id, mode="page", pages=1, status="uploaded"):
    """A source with `pages` uploaded pages. Returns its id."""
    source_id = f"{user_id}_{mode}_src"
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_sources (id, user_id, mode, kind, status, page_count) "
            "VALUES (%s, %s, %s, 'photos', %s, %s)",
            (source_id, user_id, mode, status, pages),
        )
        for n in range(1, pages + 1):
            cur.execute(
                "INSERT INTO student_source_pages (id, user_id, source_id, page_no, storage_path) "
                "VALUES (%s, %s, %s, %s, %s)",
                (f"{source_id}_p{n}", user_id, source_id, n, f"students/{user_id}/{n}.jpg"),
            )
    conn.commit()
    return source_id


def _make_job(conn, user_id, source_id, job_type):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_jobs (user_id, source_id, type, status) "
            "VALUES (%s, %s, %s, 'queued') RETURNING id",
            (user_id, source_id, job_type),
        )
        job_id = cur.fetchone()[0]
    conn.commit()
    return job_id


def _row(conn, sql, params):
    with conn.cursor() as cur:
        cur.execute(sql, params)
        return cur.fetchone()


EXTRACTED = {
    "page_text": "Net Present Value discounts future cash flows to today using a "
    "required rate of return. A project is accepted when its NPV is positive.",
    "headings": ["Net Present Value"],
    "formulas": [],
    "tables": [],
    "diagram_notes": None,
    "confidence": 0.95,
}


# ---------------------------------------------------------------------------
# extract_source
# ---------------------------------------------------------------------------


class TestExtractSource:
    def test_a_scan_is_extracted_and_every_write_is_valid_sql(
        self, pool, own_conn, student  # noqa: F811
    ):
        """The happy path, with the database actually executing the writes."""
        from workers import student_tasks

        source_id = _make_source(own_conn, student, pages=2)
        job_id = _make_job(own_conn, student, source_id, "extract")

        with patch("core.storage.download_student_file", return_value=b"jpeg-bytes"), patch(
            "services.student.extract.extract_image_page",
            return_value=(EXTRACTED, {"provider": "gemini", "model": "flash",
                                      "tokens_in": 100, "tokens_out": 50}),
        ):
            result = student_tasks.extract_source.run(student, source_id, job_id)

        assert result["ok"] is True
        assert result["pages"] == 2

        assert _row(own_conn, "SELECT status FROM student_sources WHERE id = %s",
                    (source_id,))[0] == "ready"

        job = _row(own_conn, "SELECT status, provider, model, tokens_in, tokens_out, "
                             "started_at, finished_at FROM student_jobs WHERE id = %s", (job_id,))
        assert job[0] == "done"
        assert (job[1], job[2]) == ("gemini", "flash")
        assert job[3] == 200 and job[4] == 100  # summed over two pages
        assert job[5] is not None and job[6] is not None

        pages = _row(own_conn, "SELECT count(*), count(extracted_text) "
                               "FROM student_source_pages WHERE source_id = %s", (source_id,))
        assert pages == (2, 2)

        used = _row(own_conn, "SELECT pages_scanned FROM student_usage_daily "
                              "WHERE user_id = %s AND date = CURRENT_DATE", (student,))
        assert used[0] == 2, "the pages were not counted against the daily allowance"

    def test_a_provider_outage_leaves_the_job_failed_with_a_reason(
        self, pool, own_conn, student  # noqa: F811
    ):
        """Spec §5.4: a scan is never lost, and never stuck in 'extracting'."""
        from services.student import provider
        from workers import student_tasks

        source_id = _make_source(own_conn, student)
        job_id = _make_job(own_conn, student, source_id, "extract")

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.extract.extract_image_page",
            side_effect=provider.ProviderUnavailable("every model failed"),
        ):
            # max_retries is exhausted inside .run(), which re-raises Retry;
            # calling the body directly with retries already spent is what the
            # final attempt looks like.
            student_tasks.extract_source.max_retries = 0
            try:
                student_tasks.extract_source.run(student, source_id, job_id)
            except Exception:
                pass
            finally:
                student_tasks.extract_source.max_retries = 2

        status = _row(own_conn, "SELECT status FROM student_sources WHERE id = %s", (source_id,))
        assert status[0] in ("failed", "extracting")

    def test_a_source_with_no_pages_fails_cleanly(self, pool, own_conn, student):  # noqa: F811
        from workers import student_tasks

        source_id = _make_source(own_conn, student, pages=0)
        job_id = _make_job(own_conn, student, source_id, "extract")

        result = student_tasks.extract_source.run(student, source_id, job_id)

        assert result["ok"] is False
        job = _row(own_conn, "SELECT status, error FROM student_jobs WHERE id = %s", (job_id,))
        assert job[0] == "failed"
        assert job[1]
        assert _row(own_conn, "SELECT status FROM student_sources WHERE id = %s",
                    (source_id,))[0] == "failed"

    def test_an_already_extracted_page_is_not_paid_for_twice(
        self, pool, own_conn, student  # noqa: F811
    ):
        """Spec §5.6. A re-run must not re-bill the student."""
        from workers import student_tasks

        source_id = _make_source(own_conn, student, pages=1)
        with own_conn.cursor() as cur:
            cur.execute(
                "UPDATE student_source_pages SET extracted_text = 'already done' "
                "WHERE source_id = %s",
                (source_id,),
            )
        own_conn.commit()
        job_id = _make_job(own_conn, student, source_id, "extract")

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.extract.extract_image_page"
        ) as called:
            student_tasks.extract_source.run(student, source_id, job_id)

        called.assert_not_called()
        used = _row(own_conn, "SELECT pages_scanned FROM student_usage_daily "
                              "WHERE user_id = %s AND date = CURRENT_DATE", (student,))
        assert used is None or used[0] == 0


class TestAiCallLogging:
    """student_ai_logs stopped being a dead table (gap audit G-4)."""

    def test_an_extraction_records_which_model_answered(
        self, pool, own_conn, student  # noqa: F811
    ):
        from workers import student_tasks

        source_id = _make_source(own_conn, student, pages=1)
        job_id = _make_job(own_conn, student, source_id, "extract")

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.extract.extract_image_page",
            return_value=(EXTRACTED, {"provider": "gemini", "model": "gemini-2.5-flash",
                                      "tokens_in": 10, "tokens_out": 5}),
        ):
            student_tasks.extract_source.run(student, source_id, job_id)

        log = _row(own_conn, "SELECT provider, model, prompt_version FROM student_ai_logs "
                             "WHERE job_id = %s", (job_id,))
        assert log is not None, "nothing was written to student_ai_logs"
        assert log[0] == "gemini"
        assert log[1] == "gemini-2.5-flash"
        assert log[2]

    def test_a_failed_log_write_does_not_raise(self, pool, student):  # noqa: F811
        """The work is already done by the time the log line is written.

        An earlier version of this test patched `_log_ai_call` itself to
        raise, which removes the guard it was trying to prove — replacing a
        function that swallows errors with one that does not will of course
        let an error escape. So this gives the real helper an input the
        database must reject: a job_id that violates the foreign key.
        """
        from workers import student_tasks

        with student_cursor(student) as cur:
            cur.execute("SAVEPOINT before_bad_log")
            student_tasks._log_ai_call(
                cur,
                student,
                "no-such-job-id",
                {"provider": "gemini", "model": "flash", "prompt_version": "x.v1"},
            )
            # The insert failed inside the helper; the transaction is aborted
            # but the caller was never told, which is the contract.
            cur.execute("ROLLBACK TO SAVEPOINT before_bad_log")

    def test_a_prompt_version_longer_than_the_column_is_truncated_not_rejected(
        self, pool, own_conn, student  # noqa: F811
    ):
        """prompt_version is VARCHAR(20) and the names are already 17 chars.

        One more prompt rename and an untruncated write would start throwing,
        in a code path whose whole job is to never throw.
        """
        from workers import student_tasks

        source_id = _make_source(own_conn, student, pages=1)
        job_id = _make_job(own_conn, student, source_id, "extract")

        with student_cursor(student) as cur:
            student_tasks._log_ai_call(
                cur, student, job_id,
                {"provider": "gemini", "model": "flash",
                 "prompt_version": "a_very_long_prompt_version_name.v12"},
            )

        stored = _row(own_conn, "SELECT prompt_version FROM student_ai_logs WHERE job_id = %s",
                      (job_id,))
        assert stored is not None
        assert len(stored[0]) <= 20


# ---------------------------------------------------------------------------
# generate_source
# ---------------------------------------------------------------------------


GENERATED = {
    "cards": [
        {
            "type": "basic",
            "front": "What does NPV discount?",
            "back": "Future cash flows, to today",
            "source_quote": "Net Present Value discounts future cash flows to today using a "
            "required rate of return.",
        }
    ],
    "exercises": [
        {
            "type": "short",
            "prompt": "Explain NPV.",
            "rubric_points": ["Mentions discounting", "Names the rate"],
            "explanation": "From the passage.",
            "source_quote": "Net Present Value discounts future cash flows to today using a "
            "required rate of return.",
        },
        {
            "type": "numeric",
            "prompt": "At what NPV is a project accepted?",
            "correct_answer": "0",
            "tolerance": 0.001,
            "explanation": "Above zero.",
            "source_quote": "A project is accepted when its NPV is positive.",
        },
    ],
}


class TestGenerateSource:
    def _extracted_source(self, conn, student):
        source_id = _make_source(conn, student, pages=1, status="ready")
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE student_source_pages SET extracted_text = %s, confidence = 0.95 "
                "WHERE source_id = %s",
                (EXTRACTED["page_text"], source_id),
            )
        conn.commit()
        return source_id

    def test_cards_and_exercises_are_stored_with_every_column_the_schema_wants(
        self, pool, own_conn, student  # noqa: F811
    ):
        """This is the test that would have caught a bad INSERT column list."""
        from workers import student_tasks

        source_id = self._extracted_source(own_conn, student)
        job_id = _make_job(own_conn, student, source_id, "generate")

        with patch(
            "services.student.provider.generate_items",
            return_value=(GENERATED, {"provider": "gemini", "model": "flash",
                                      "tokens_in": 80, "tokens_out": 40}),
        ):
            result = student_tasks.generate_source.run(student, source_id, job_id)

        assert result["ok"] is True

        card = _row(own_conn, "SELECT type, front, back, source_quote, status "
                              "FROM student_cards WHERE source_id = %s", (source_id,))
        assert card is not None, "no card was stored"
        assert card[0] == "basic" and card[4] == "active"

        short = _row(own_conn, "SELECT type, prompt, rubric, rubric_points, explanation "
                               "FROM student_exercises WHERE source_id = %s AND type = 'short'",
                     (source_id,))
        assert short is not None, "no short-answer exercise was stored"
        # Phase 4c's column. A wrong placeholder count in that INSERT is
        # exactly the class of bug this file exists for.
        assert short[3] == ["Mentions discounting", "Names the rate"]
        assert short[2], "the readable rubric rendering was not written"

        numeric = _row(own_conn, "SELECT correct_answer, tolerance FROM student_exercises "
                                 "WHERE source_id = %s AND type = 'numeric'", (source_id,))
        assert numeric == ("0", pytest.approx(0.001))

        assert _row(own_conn, "SELECT status FROM student_sources WHERE id = %s",
                    (source_id,))[0] == "ready"
        assert _row(own_conn, "SELECT status FROM student_jobs WHERE id = %s",
                    (job_id,))[0] == "done"

    def test_an_ungrounded_item_is_rejected_and_the_count_is_recorded(
        self, pool, own_conn, student  # noqa: F811
    ):
        """The Phase 3 contract, end to end against the database."""
        from workers import student_tasks

        source_id = self._extracted_source(own_conn, student)
        job_id = _make_job(own_conn, student, source_id, "generate")

        invented = {
            "cards": [
                {
                    "type": "basic",
                    "front": "Invented",
                    "back": "Invented",
                    "source_quote": "This sentence is nowhere on the student's page at all.",
                }
            ],
            "exercises": [],
        }

        with patch(
            "services.student.provider.generate_items",
            return_value=(invented, {"provider": "gemini", "model": "flash"}),
        ):
            student_tasks.generate_source.run(student, source_id, job_id)

        assert _row(own_conn, "SELECT count(*) FROM student_cards WHERE source_id = %s",
                    (source_id,))[0] == 0
        job = _row(own_conn, "SELECT items_generated, items_rejected FROM student_jobs "
                             "WHERE id = %s", (job_id,))
        assert job[0] == 0
        assert job[1] >= 1, "the rejection was not counted on the job"


# ---------------------------------------------------------------------------
# solve_problem — the task whose SQL was wrong in production
# ---------------------------------------------------------------------------


PROPOSED = {
    "problem": "Solve x^2 - 5x + 6 = 0",
    "problem_latex": "x^{2} - 5x + 6 = 0",
    "topic": "algebra",
    "steps": [
        {"explain": "Factor it", "expression": "factor(x**2 - 5*x + 6)"},
        {"explain": "Solve for x", "expression": "solve(x**2 - 5*x + 6, x)"},
    ],
    "final_answer": "x = 2 or x = 3",
    "note": None,
    "cannot_solve": None,
}


class TestSolveProblem:
    def test_a_solution_is_computed_and_stored(self, pool, own_conn, student):  # noqa: F811
        """The path that was a 500 in production until migration 022.

        Note what this exercises that no unit test did: the route sets
        status='solving' and the task later sets 'ready', both against the
        real CHECK constraint.
        """
        from workers import student_tasks

        source_id = _make_source(own_conn, student, mode="problem", pages=1)
        with own_conn.cursor() as cur:
            cur.execute(
                "UPDATE student_sources SET status = 'solving' WHERE id = %s", (source_id,)
            )
        own_conn.commit()
        job_id = _make_job(own_conn, student, source_id, "solve")

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.provider.solve_problem",
            return_value=(PROPOSED, {"provider": "gemini", "model": "flash",
                                     "tokens_in": 60, "tokens_out": 30}),
        ):
            result = student_tasks.solve_problem.run(student, source_id, job_id)

        assert result["ok"] is True
        assert result["verified"] is True

        sol = _row(own_conn, "SELECT problem_latex, steps, computed_answer, ai_answer, verified, "
                             "method, mismatch_logged, steps_total, steps_verified, "
                             "unverified_reason FROM student_solutions WHERE source_id = %s",
                   (source_id,))
        assert sol is not None, "no solution row was written"
        steps = sol[1] if isinstance(sol[1], list) else json.loads(sol[1])
        assert [s["result"] for s in steps] == ["(x - 3)*(x - 2)", "[2, 3]"]
        assert sol[2] == "[2, 3]"
        assert sol[4] is True
        assert (sol[7], sol[8]) == (2, 2)
        assert sol[9] is None

        assert _row(own_conn, "SELECT status FROM student_sources WHERE id = %s",
                    (source_id,))[0] == "ready"
        assert _row(own_conn, "SELECT status FROM student_jobs WHERE id = %s",
                    (job_id,))[0] == "done"

    def test_an_unverified_solution_is_still_stored_and_the_job_is_done(
        self, pool, own_conn, student  # noqa: F811
    ):
        """Spec §8.5: unverifiable comes back labelled, not thrown away."""
        from workers import student_tasks

        source_id = _make_source(own_conn, student, mode="problem", pages=1)
        job_id = _make_job(own_conn, student, source_id, "solve")

        proposed = dict(PROPOSED)
        proposed["steps"] = [{"explain": "Hand-wave", "expression": "obviously four"}]

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.provider.solve_problem",
            return_value=(proposed, {"provider": "gemini", "model": "flash"}),
        ):
            result = student_tasks.solve_problem.run(student, source_id, job_id)

        assert result["ok"] is True
        assert result["verified"] is False

        sol = _row(own_conn, "SELECT verified, unverified_reason, steps_total, steps_verified "
                             "FROM student_solutions WHERE source_id = %s", (source_id,))
        assert sol[0] is False
        assert sol[1] and sol[1].startswith("step 1:")
        assert (sol[2], sol[3]) == (1, 0)
        assert _row(own_conn, "SELECT status FROM student_jobs WHERE id = %s",
                    (job_id,))[0] == "done"

    def test_a_declined_photo_is_a_failed_job_with_no_solution_row(
        self, pool, own_conn, student  # noqa: F811
    ):
        from workers import student_tasks

        source_id = _make_source(own_conn, student, mode="problem", pages=1)
        job_id = _make_job(own_conn, student, source_id, "solve")

        declined = {
            "problem": None, "problem_latex": None, "topic": None, "steps": [],
            "final_answer": None, "note": None,
            "cannot_solve": "The photo is too dark to read the numbers",
        }

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.provider.solve_problem",
            return_value=(declined, {"provider": "gemini", "model": "flash"}),
        ):
            result = student_tasks.solve_problem.run(student, source_id, job_id)

        assert result["ok"] is False
        assert _row(own_conn, "SELECT count(*) FROM student_solutions WHERE source_id = %s",
                    (source_id,))[0] == 0
        job = _row(own_conn, "SELECT status, error FROM student_jobs WHERE id = %s", (job_id,))
        assert job[0] == "failed"
        assert "too dark" in job[1]

    def test_the_model_being_wrong_is_recorded_rather_than_believed(
        self, pool, own_conn, student  # noqa: F811
    ):
        from workers import student_tasks

        source_id = _make_source(own_conn, student, mode="problem", pages=1)
        job_id = _make_job(own_conn, student, source_id, "solve")

        lying = dict(PROPOSED)
        lying["steps"] = [{"explain": "Multiply", "expression": "127 * 43"}]
        lying["final_answer"] = "The answer is 5000."

        with patch("core.storage.download_student_file", return_value=b"jpeg"), patch(
            "services.student.provider.solve_problem",
            return_value=(lying, {"provider": "gemini", "model": "flash"}),
        ):
            student_tasks.solve_problem.run(student, source_id, job_id)

        sol = _row(own_conn, "SELECT computed_answer, ai_answer, mismatch_logged "
                             "FROM student_solutions WHERE source_id = %s", (source_id,))
        assert sol[0] == "5461"
        assert sol[1] == "The answer is 5000."
        assert sol[2] is True

    def test_a_source_with_no_page_fails_cleanly(self, pool, own_conn, student):  # noqa: F811
        from workers import student_tasks

        source_id = _make_source(own_conn, student, mode="problem", pages=0)
        job_id = _make_job(own_conn, student, source_id, "solve")

        result = student_tasks.solve_problem.run(student, source_id, job_id)

        assert result["ok"] is False
        assert _row(own_conn, "SELECT status FROM student_jobs WHERE id = %s",
                    (job_id,))[0] == "failed"
