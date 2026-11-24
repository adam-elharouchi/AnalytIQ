"""
Integration tests — the Phase 4c schema against a real Postgres database.

Migration 021 touches three tables. The one that needs proving is
student_attempts: it now carries `criteria`, the per-point evidence behind a
mark, which quotes the student's own words back. That is more personal than
anything the schema held before, so the isolation test here reads it with no
WHERE clause and expects nothing back.

Requires a disposable database (TEST_DATABASE_URL, or a local DATABASE_URL);
skipped otherwise, like the rest of the integration tier.
"""

import json

import pytest

from core.student_db import student_cursor
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    admin_conn,
    own_conn,
    pool,
)


@pytest.fixture
def two_students_with_attempts(own_conn):  # noqa: F811
    """Two students, each with a short exercise and a marked attempt on it."""
    alice, bob = make_user_id(), make_user_id()
    with own_conn.cursor() as cur:
        for uid in (alice, bob):
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
                (uid, f"User {uid}", f"{uid}@example.edu"),
            )
            cur.execute(
                "INSERT INTO student_sources (id, user_id, title) VALUES (%s, %s, %s)",
                (f"{uid}_src", uid, f"{uid} notes"),
            )
            cur.execute(
                "INSERT INTO student_exercises "
                "(id, user_id, source_id, type, prompt, rubric, rubric_points, source_quote) "
                "VALUES (%s, %s, %s, 'short', %s, %s, %s, %s)",
                (
                    f"{uid}_ex",
                    uid,
                    f"{uid}_src",
                    f"question for {uid}",
                    "- A point",
                    json.dumps(["A point"]),
                    "a quote from the page",
                ),
            )
            cur.execute(
                "INSERT INTO student_attempts "
                "(id, user_id, exercise_id, answer, score, feedback, graded_by, criteria, "
                " graded_at) "
                "VALUES (%s, %s, %s, %s, 1.0, 'All 1 points covered.', 'ai', %s, "
                " CURRENT_TIMESTAMP)",
                (
                    f"{uid}_att",
                    uid,
                    f"{uid}_ex",
                    f"private answer written by {uid}",
                    json.dumps(
                        [{"point": "A point", "met": True, "evidence": f"written by {uid}"}]
                    ),
                ),
            )
    own_conn.commit()
    yield alice, bob
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id IN (%s, %s)", (alice, bob))
    own_conn.commit()


class TestMigration021:
    @pytest.mark.parametrize(
        "table,column,data_type",
        [
            ("student_exercises", "rubric_points", "jsonb"),
            ("student_attempts", "criteria", "jsonb"),
            ("student_attempts", "graded_at", "timestamp without time zone"),
            ("student_usage_daily", "answers_graded", "integer"),
        ],
    )
    def test_the_column_exists_with_the_expected_type(
        self, own_conn, table, column, data_type  # noqa: F811
    ):
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = %s AND column_name = %s",
                (table, column),
            )
            row = cur.fetchone()
        assert row is not None, f"migration 021 did not add {table}.{column}"
        assert row[0] == data_type

    def test_the_old_rubric_column_is_untouched(self, own_conn):  # noqa: F811
        """Every exercise generated before Phase 4c still has only this one.

        Dropping or renaming it would orphan them, and rubric.parse_points
        reads it as the fallback.
        """
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT data_type FROM information_schema.columns "
                "WHERE table_name = 'student_exercises' AND column_name = 'rubric'"
            )
            assert cur.fetchone()[0] == "text"

    def test_the_grading_counter_defaults_to_zero(self, own_conn):  # noqa: F811
        uid = make_user_id()
        with own_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
                (uid, "Counter", f"{uid}@example.edu"),
            )
            cur.execute(
                "INSERT INTO student_usage_daily (user_id, pages_scanned) VALUES (%s, 3)",
                (uid,),
            )
            cur.execute(
                "SELECT answers_graded FROM student_usage_daily WHERE user_id = %s", (uid,)
            )
            value = cur.fetchone()[0]
            cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
        own_conn.commit()
        assert value == 0

    def test_the_partial_index_for_the_backfill_exists(self, own_conn):  # noqa: F811
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT indexdef FROM pg_indexes WHERE indexname = "
                "'idx_student_attempts_ungraded'"
            )
            row = cur.fetchone()
        assert row is not None
        assert "score IS NULL" in row[0]


class TestAttemptIsolation:
    def test_an_unfiltered_select_returns_only_own_attempts(
        self, pool, two_students_with_attempts  # noqa: F811
    ):
        alice, _bob = two_students_with_attempts
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT user_id FROM student_attempts")
            assert {r[0] for r in cur.fetchall()} == {alice}

    def test_the_evidence_quotes_do_not_leak(
        self, pool, two_students_with_attempts  # noqa: F811
    ):
        """`criteria` quotes the student's own words. It is the most personal
        column in the schema, so it gets its own assertion rather than
        riding on the table-level one."""
        alice, bob = two_students_with_attempts
        with student_cursor(bob, commit=False) as cur:
            cur.execute("SELECT user_id, answer, criteria FROM student_attempts")
            rows = cur.fetchall()
        assert {r[0] for r in rows} == {bob}
        assert all(alice not in (r[1] or "") for r in rows)
        assert all(alice not in json.dumps(r[2] or []) for r in rows)

    def test_cannot_mark_another_students_attempt(
        self, pool, two_students_with_attempts  # noqa: F811
    ):
        alice, bob = two_students_with_attempts
        with student_cursor(alice) as cur:
            cur.execute(
                "UPDATE student_attempts SET score = 0, feedback = 'tampered' WHERE id = %s",
                (f"{bob}_att",),
            )
            assert cur.rowcount == 0

    def test_cannot_read_another_students_rubric_points(
        self, pool, two_students_with_attempts  # noqa: F811
    ):
        alice, bob = two_students_with_attempts
        with student_cursor(alice, commit=False) as cur:
            cur.execute(
                "SELECT rubric_points FROM student_exercises WHERE id = %s", (f"{bob}_ex",)
            )
            assert cur.fetchone() is None

    def test_the_grading_counter_is_per_student(
        self, pool, two_students_with_attempts  # noqa: F811
    ):
        """The cap must not be shared, or one student exhausts another's."""
        from services.student import usage

        alice, bob = two_students_with_attempts
        with student_cursor(alice) as cur:
            usage.record_grading(cur, alice, 5)
        with student_cursor(alice, commit=False) as cur:
            assert usage.answers_graded_today(cur, alice) == 5
        with student_cursor(bob, commit=False) as cur:
            assert usage.answers_graded_today(cur, bob) == 0
