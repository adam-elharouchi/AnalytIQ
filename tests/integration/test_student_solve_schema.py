"""
Integration tests — the Phase 4b solve schema against a real Postgres database.

Two things need a real database to be worth asserting:

  * **Migration 020's columns exist and carry the right defaults.** A unit test
    cannot catch a typo in DDL; only running it can.
  * **The new columns are inside the existing RLS policy.** This is the one
    that could plausibly be wrong without anyone noticing. The policy in
    migration 017 is ``FOR ALL`` on the table, so adding a column should be
    covered automatically — but "should be" is exactly the kind of assumption
    that put 0 policies on 13 tables in the first place. So the queries here
    are written with no WHERE clause, the way a buggy query would be, and the
    database is expected to return nothing anyway.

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

SOLVE_COLUMNS = {
    "steps_total": ("integer", "0"),
    "steps_verified": ("integer", "0"),
    "unverified_reason": ("text", None),
}


@pytest.fixture
def two_students_with_solutions(own_conn):  # noqa: F811
    """Two students, each with a problem source and one stored solution."""
    alice, bob = make_user_id(), make_user_id()
    with own_conn.cursor() as cur:
        for uid in (alice, bob):
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
                (uid, f"User {uid}", f"{uid}@example.edu"),
            )
            cur.execute(
                "INSERT INTO student_sources (id, user_id, title, mode) "
                "VALUES (%s, %s, %s, 'problem')",
                (f"{uid}_src", uid, f"{uid} problem"),
            )
            cur.execute(
                "INSERT INTO student_solutions "
                "(id, user_id, source_id, problem_latex, steps, computed_answer, ai_answer, "
                " verified, method, steps_total, steps_verified, unverified_reason) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, true, 'sympy', 2, 2, %s)",
                (
                    f"{uid}_sol",
                    uid,
                    f"{uid}_src",
                    f"secret problem for {uid}",
                    json.dumps([{"explain": "Solve", "expression": "1+1", "result": "2"}]),
                    f"secret answer for {uid}",
                    "the model's claim",
                    None,
                ),
            )
    own_conn.commit()
    yield alice, bob
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id IN (%s, %s)", (alice, bob))
    own_conn.commit()


class TestMigration020:
    @pytest.mark.parametrize("column", sorted(SOLVE_COLUMNS))
    def test_the_column_exists_with_the_expected_type(self, own_conn, column):  # noqa: F811
        expected_type, expected_default = SOLVE_COLUMNS[column]
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT data_type, column_default, is_nullable FROM information_schema.columns "
                "WHERE table_name = 'student_solutions' AND column_name = %s",
                (column,),
            )
            row = cur.fetchone()
        assert row is not None, f"migration 020 did not add {column}"
        assert row[0] == expected_type
        if expected_default is None:
            assert row[2] == "YES", f"{column} should be nullable"
        else:
            assert expected_default in (row[1] or ""), f"{column} lost its default"

    def test_the_counts_default_to_zero_rather_than_null(self, own_conn):  # noqa: F811
        """A null count would make "4 of 6 steps" render as "null of null"."""
        uid = make_user_id()
        with own_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
                (uid, "Counter", f"{uid}@example.edu"),
            )
            cur.execute(
                "INSERT INTO student_sources (id, user_id, mode) VALUES (%s, %s, 'problem')",
                (f"{uid}_src", uid),
            )
            cur.execute(
                "INSERT INTO student_solutions (id, user_id, source_id) VALUES (%s, %s, %s)",
                (f"{uid}_sol", uid, f"{uid}_src"),
            )
            cur.execute(
                "SELECT steps_total, steps_verified, verified, mismatch_logged "
                "FROM student_solutions WHERE id = %s",
                (f"{uid}_sol",),
            )
            row = cur.fetchone()
            cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
        own_conn.commit()
        assert row == (0, 0, False, False)

    def test_the_indexes_exist(self, own_conn):  # noqa: F811
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT indexname FROM pg_indexes "
                "WHERE tablename IN ('student_solutions', 'student_jobs')"
            )
            names = {r[0] for r in cur.fetchall()}
        assert "idx_student_solutions_user_created" in names
        assert "idx_student_jobs_source_type" in names


class TestSolutionIsolation:
    def test_an_unfiltered_select_returns_only_own_solutions(
        self, pool, two_students_with_solutions  # noqa: F811
    ):
        """No WHERE clause at all. The database must still scope it."""
        alice, _bob = two_students_with_solutions
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT user_id FROM student_solutions")
            owners = {r[0] for r in cur.fetchall()}
        assert owners == {alice}

    def test_the_new_columns_do_not_leak(self, pool, two_students_with_solutions):  # noqa: F811
        """Selecting the Phase 4b columns specifically is still scoped.

        The policy is FOR ALL on the table, so this should hold by
        construction — which is why it is worth one assertion rather than
        trusting the construction.
        """
        alice, bob = two_students_with_solutions
        with student_cursor(bob, commit=False) as cur:
            cur.execute(
                "SELECT user_id, steps_total, steps_verified, unverified_reason, problem_latex "
                "FROM student_solutions"
            )
            rows = cur.fetchall()
        assert {r[0] for r in rows} == {bob}
        assert all(alice not in (r[4] or "") for r in rows)

    def test_knowing_the_exact_id_is_not_enough(
        self, pool, two_students_with_solutions  # noqa: F811
    ):
        alice, bob = two_students_with_solutions
        with student_cursor(alice, commit=False) as cur:
            cur.execute(
                "SELECT computed_answer FROM student_solutions WHERE id = %s", (f"{bob}_sol",)
            )
            assert cur.fetchone() is None

    def test_cannot_update_another_students_solution(
        self, pool, two_students_with_solutions  # noqa: F811
    ):
        alice, bob = two_students_with_solutions
        with student_cursor(alice) as cur:
            cur.execute(
                "UPDATE student_solutions SET computed_answer = 'tampered' WHERE id = %s",
                (f"{bob}_sol",),
            )
            assert cur.rowcount == 0
        with student_cursor(bob, commit=False) as cur:
            cur.execute("SELECT computed_answer FROM student_solutions WHERE id = %s",
                        (f"{bob}_sol",))
            assert cur.fetchone()[0] == f"secret answer for {bob}"

    def test_cannot_delete_another_students_solution(
        self, pool, two_students_with_solutions  # noqa: F811
    ):
        alice, bob = two_students_with_solutions
        with student_cursor(alice) as cur:
            cur.execute("DELETE FROM student_solutions WHERE id = %s", (f"{bob}_sol",))
            assert cur.rowcount == 0

    def test_cannot_insert_a_solution_owned_by_another_student(
        self, pool, two_students_with_solutions  # noqa: F811
    ):
        import psycopg2

        alice, bob = two_students_with_solutions
        with pytest.raises(psycopg2.Error):
            with student_cursor(alice) as cur:
                cur.execute(
                    "INSERT INTO student_solutions (user_id, source_id, computed_answer) "
                    "VALUES (%s, %s, 'planted')",
                    (bob, f"{bob}_src"),
                )
