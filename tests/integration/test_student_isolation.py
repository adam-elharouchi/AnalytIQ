"""
Integration tests — student data isolation against a real Postgres database.

This file is the evidence behind the Phase 1 acceptance criterion in
AnalytIQ_Mobile_Spec.pdf §10 ("another account can't read them") and the first
required test in §12 ("A student can never read another student's sources,
pages, cards or attempts").

It tests the thing that is easy to get wrong rather than the thing that is easy
to test. Asserting that ``SELECT ... WHERE user_id = %s`` returns only that
user's rows proves nothing — it would pass with no security at all. So the
queries here are deliberately written *without* a WHERE clause, the way a buggy
query would be, and the database is expected to return nothing anyway.

Requires a disposable database (TEST_DATABASE_URL, or a local DATABASE_URL);
skipped otherwise, like the rest of the integration tier.
"""

from urllib.parse import urlparse

import psycopg2
import pytest

from core import database
from core.student_db import (
    STUDENT_DB_ROLE,
    StudentIsolationError,
    StudentRoleUnavailable,
    student_cursor,
    student_rls_available,
)
from tests.integration.conftest import make_user_id


STUDENT_TABLES = [
    "student_profiles",
    "student_courses",
    "student_sources",
    "student_source_pages",
    "student_jobs",
    "student_ai_logs",
    "student_cards",
    "student_card_state",
    "student_card_reviews",
    "student_exercises",
    "student_solutions",
    "student_attempts",
    "student_usage_daily",
    "student_devices",
]


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


#: A login role that is deliberately NOT a member of student_api.
OUTSIDER_ROLE = "inttest_outsider"


def _drop_role_if_exists(conn, role):
    """Remove a role and everything that depends on it, in this database.

    DROP ROLE alone fails with DependentObjectsStillExist while the role still
    holds any privilege — a schema USAGE grant is enough. DROP OWNED BY clears
    those first. Guarded on existence so it is safe to call before creating the
    role as well as after, which means a previous interrupted run cannot leave
    a role behind that breaks the next one.
    """
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
        if cur.fetchone() is None:
            return
        cur.execute(f'DROP OWNED BY "{role}"')
        cur.execute(f'DROP ROLE "{role}"')


@pytest.fixture
def own_conn(db_conn):
    """A connection belonging to this module alone.

    These tests must COMMIT: student_cursor() opens its own pooled connections,
    which cannot see uncommitted work on somebody else's. But ``db_conn`` is
    session-scoped and shared with the whole integration tier, and the ``tx``
    fixture wraps each test in a savepoint on it. Committing it would destroy
    those savepoints, and — worse — any statement that fails leaves it in an
    aborted transaction, after which every later test using it dies with
    InFailedSqlTransaction. That is exactly how an earlier version of this file
    turned one bad teardown into nine broken tests in CI.

    So: depend on db_conn, which guarantees migrations have been applied, and
    then do all reading and writing here instead.
    """
    from tests.integration.conftest import integration_database_url

    conn = psycopg2.connect(integration_database_url())
    conn.autocommit = False
    yield conn
    try:
        conn.rollback()
    finally:
        conn.close()


@pytest.fixture
def admin_conn(db_conn):
    """An autocommit connection for role lifecycle (CREATE/DROP ROLE).

    Autocommit so that a failed DDL statement cannot leave a transaction open
    for anything else to trip over, and separate from ``own_conn`` so role
    management and data setup cannot interfere with one another.
    """
    from tests.integration.conftest import integration_database_url

    conn = psycopg2.connect(integration_database_url())
    conn.autocommit = True
    yield conn
    conn.close()


@pytest.fixture
def pool(own_conn, monkeypatch):
    """Point core.database's pool at the integration database."""
    from psycopg2 import pool as pg_pool

    from tests.integration.conftest import integration_database_url

    created = pg_pool.ThreadedConnectionPool(minconn=1, maxconn=4, dsn=integration_database_url())
    monkeypatch.setattr(database, "db_pool", created)
    yield created
    created.closeall()


@pytest.fixture
def two_students(own_conn):
    """Two real users, each with a source and a page. Removed on teardown."""
    alice, bob = make_user_id(), make_user_id()
    with own_conn.cursor() as cur:
        for uid in (alice, bob):
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
                (uid, f"User {uid}", f"{uid}@example.edu"),
            )
            cur.execute(
                "INSERT INTO student_sources (id, user_id, title) VALUES (%s, %s, %s)",
                (f"{uid}_src", uid, f"{uid} lecture"),
            )
            cur.execute(
                "INSERT INTO student_source_pages (id, user_id, source_id, page_no, extracted_text) "
                "VALUES (%s, %s, %s, 1, %s)",
                (f"{uid}_pg", uid, f"{uid}_src", f"secret text for {uid}"),
            )
    own_conn.commit()
    yield alice, bob
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id IN (%s, %s)", (alice, bob))
    own_conn.commit()


# ---------------------------------------------------------------------------
# The schema and the role exist
# ---------------------------------------------------------------------------


class TestStudentSchema:
    def test_every_student_table_exists(self, own_conn):
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public' "
                "AND tablename LIKE 'student\\_%'"
            )
            found = {r[0] for r in cur.fetchall()}
        assert set(STUDENT_TABLES) <= found

    def test_every_student_table_has_rls_enabled(self, own_conn):
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relrowsecurity AND relname LIKE 'student\\_%'"
            )
            with_rls = {r[0] for r in cur.fetchall()}
        missing = set(STUDENT_TABLES) - with_rls
        assert not missing, f"RLS not enabled on: {sorted(missing)}"

    def test_every_student_table_has_a_policy(self, own_conn):
        with own_conn.cursor() as cur:
            cur.execute(
                "SELECT tablename FROM pg_policies WHERE schemaname = 'public' "
                "AND tablename LIKE 'student\\_%'"
            )
            with_policy = {r[0] for r in cur.fetchall()}
        missing = set(STUDENT_TABLES) - with_policy
        assert not missing, f"No RLS policy on: {sorted(missing)}"

    def test_student_role_cannot_bypass_rls(self, own_conn):
        """The whole mechanism rests on this one attribute."""
        with own_conn.cursor() as cur:
            cur.execute("SELECT rolbypassrls FROM pg_roles WHERE rolname = %s", (STUDENT_DB_ROLE,))
            row = cur.fetchone()
        assert row is not None, f"{STUDENT_DB_ROLE} role does not exist"
        assert row[0] is False, f"{STUDENT_DB_ROLE} can bypass RLS — policies would be decoration"

    def test_rls_availability_reports_true(self, pool):
        assert student_rls_available() is True


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------


class TestCrossAccountReads:
    def test_unfiltered_select_returns_only_own_sources(self, pool, two_students):
        """A query with no WHERE clause at all must still be scoped."""
        alice, bob = two_students
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT user_id FROM student_sources")
            owners = {r[0] for r in cur.fetchall()}
        assert owners == {alice}, "Alice saw rows she does not own"

    def test_unfiltered_select_returns_only_own_pages(self, pool, two_students):
        alice, bob = two_students
        with student_cursor(bob, commit=False) as cur:
            cur.execute("SELECT user_id, extracted_text FROM student_source_pages")
            rows = cur.fetchall()
        assert {r[0] for r in rows} == {bob}
        assert all(alice not in (r[1] or "") for r in rows)

    def test_cannot_read_another_students_row_by_primary_key(self, pool, two_students):
        """Even knowing the exact id is not enough."""
        alice, bob = two_students
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT id FROM student_sources WHERE id = %s", (f"{bob}_src",))
            assert cur.fetchone() is None

    def test_cannot_read_another_students_page_text(self, pool, two_students):
        alice, bob = two_students
        with student_cursor(alice, commit=False) as cur:
            cur.execute(
                "SELECT extracted_text FROM student_source_pages WHERE id = %s", (f"{bob}_pg",)
            )
            assert cur.fetchone() is None

    def test_join_cannot_leak_another_students_rows(self, pool, two_students):
        """A join is the other way a filter gets forgotten."""
        alice, bob = two_students
        with student_cursor(alice, commit=False) as cur:
            cur.execute(
                "SELECT p.user_id FROM student_source_pages p "
                "JOIN student_sources s ON s.id = p.source_id"
            )
            owners = {r[0] for r in cur.fetchall()}
        assert owners <= {alice}

    def test_aggregate_cannot_count_another_students_rows(self, pool, two_students):
        """COUNT(*) leaks existence if RLS is not applied."""
        alice, _bob = two_students
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT count(*) FROM student_sources")
            assert cur.fetchone()[0] == 1


# ---------------------------------------------------------------------------
# Writes
# ---------------------------------------------------------------------------


class TestCrossAccountWrites:
    def test_cannot_insert_a_row_owned_by_another_student(self, pool, two_students):
        alice, bob = two_students
        with pytest.raises(psycopg2.Error) as exc:
            with student_cursor(alice) as cur:
                cur.execute(
                    "INSERT INTO student_sources (user_id, title) VALUES (%s, %s)",
                    (bob, "planted by alice"),
                )
        assert "row-level security" in str(exc.value).lower()

    def test_cannot_update_another_students_row(self, pool, two_students):
        alice, bob = two_students
        with student_cursor(alice) as cur:
            cur.execute(
                "UPDATE student_sources SET title = 'hacked' WHERE id = %s", (f"{bob}_src",)
            )
            assert cur.rowcount == 0

    def test_cannot_delete_another_students_row(self, pool, two_students):
        alice, bob = two_students
        with student_cursor(alice) as cur:
            cur.execute("DELETE FROM student_sources WHERE id = %s", (f"{bob}_src",))
            assert cur.rowcount == 0

    def test_cannot_reassign_own_row_to_another_student(self, pool, two_students):
        """WITH CHECK must stop a row being handed to someone else."""
        alice, bob = two_students
        with pytest.raises(psycopg2.Error):
            with student_cursor(alice) as cur:
                cur.execute(
                    "UPDATE student_sources SET user_id = %s WHERE id = %s", (bob, f"{alice}_src")
                )

    def test_can_write_and_read_back_own_row(self, pool, two_students):
        """The control: isolation that also blocks the owner is not isolation."""
        alice, _bob = two_students
        with student_cursor(alice) as cur:
            cur.execute(
                "INSERT INTO student_courses (user_id, name) VALUES (%s, %s) RETURNING id",
                (alice, "Corporate Finance"),
            )
            course_id = cur.fetchone()[0]
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT name FROM student_courses WHERE id = %s", (course_id,))
            assert cur.fetchone()[0] == "Corporate Finance"


# ---------------------------------------------------------------------------
# The code-layer choke point
# ---------------------------------------------------------------------------


class TestChokePoint:
    def test_refuses_to_open_without_a_user_id(self, pool):
        with pytest.raises(StudentIsolationError):
            with student_cursor() as cur:
                cur.execute("SELECT 1")

    def test_refuses_blank_user_id(self, pool):
        with pytest.raises(StudentIsolationError):
            with student_cursor("   ") as cur:
                cur.execute("SELECT 1")

    def test_without_app_user_id_the_database_returns_nothing(self, pool, two_students):
        """Belt and braces: if the code layer were bypassed entirely, RLS still denies.

        Simulates the choke point failing by setting the role but not the user,
        which is what a future refactor that drops set_config would produce.
        """
        conn = pool.getconn()
        try:
            cur = conn.cursor()
            cur.execute(f"SET LOCAL ROLE {STUDENT_DB_ROLE}")
            cur.execute("SELECT count(*) FROM student_sources")
            assert cur.fetchone()[0] == 0
            conn.rollback()
        finally:
            pool.putconn(conn)

    def test_connection_is_clean_for_the_next_borrower(self, pool, two_students):
        """A pooled connection must not leak one student's scope into the next."""
        alice, bob = two_students
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT count(*) FROM student_sources")
        with student_cursor(bob, commit=False) as cur:
            cur.execute(
                "SELECT current_setting('app.user_id', true), count(*) FROM student_sources"
            )
            setting, count = cur.fetchone()
        assert setting == bob
        assert count == 1

    def test_role_is_reset_outside_the_transaction(self, pool, two_students):
        alice, _bob = two_students
        with student_cursor(alice, commit=False):
            pass
        conn = pool.getconn()
        try:
            cur = conn.cursor()
            cur.execute("SELECT current_user")
            assert cur.fetchone()[0] != STUDENT_DB_ROLE
            conn.rollback()
        finally:
            pool.putconn(conn)

    def test_exception_inside_the_block_rolls_back(self, pool, two_students):
        alice, _bob = two_students
        with pytest.raises(RuntimeError):
            with student_cursor(alice) as cur:
                cur.execute(
                    "INSERT INTO student_courses (user_id, name) VALUES (%s, 'rolled back')",
                    (alice,),
                )
                raise RuntimeError("boom")
        with student_cursor(alice, commit=False) as cur:
            cur.execute("SELECT count(*) FROM student_courses WHERE name = 'rolled back'")
            assert cur.fetchone()[0] == 0


# ---------------------------------------------------------------------------
# Account deletion (spec §12)
# ---------------------------------------------------------------------------


class TestAccountDeletionCascade:
    def test_deleting_a_user_removes_every_student_row(self, own_conn, pool):
        """Rows, at least — files are the storage layer's half of spec §12."""
        uid = make_user_id()
        with own_conn.cursor() as cur:
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, 'Gone', %s, 'student')",
                (uid, f"{uid}@example.edu"),
            )
            cur.execute(
                "INSERT INTO student_sources (id, user_id, title) VALUES (%s, %s, 'doomed')",
                (f"{uid}_src", uid),
            )
            cur.execute(
                "INSERT INTO student_source_pages (user_id, source_id, page_no) VALUES (%s, %s, 1)",
                (uid, f"{uid}_src"),
            )
            cur.execute(
                "INSERT INTO student_cards (user_id, source_id, front, back, source_quote) "
                "VALUES (%s, %s, 'q', 'a', 'quote')",
                (uid, f"{uid}_src"),
            )
        own_conn.commit()

        with own_conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
        own_conn.commit()

        with own_conn.cursor() as cur:
            for table in ("student_sources", "student_source_pages", "student_cards"):
                cur.execute(
                    f"SELECT count(*) FROM {table} WHERE user_id = %s", (uid,)
                )  # nosec B608
                assert cur.fetchone()[0] == 0, f"{table} still has rows after account deletion"


# ---------------------------------------------------------------------------
# Deployment failure mode: the connecting role cannot SET ROLE
# ---------------------------------------------------------------------------


class TestRoleMembership:
    """The Supabase-pooler trap: migration applied by one role, app connects as
    another. Without membership every student query dies at request time with a
    Postgres error that does not say what is wrong."""

    @pytest.fixture
    def outsider_pool(self, admin_conn):
        """A pool connecting as a role that is NOT a member of student_api.

        Role lifecycle runs on admin_conn (autocommit, this module's own), never
        on the shared session connection.
        """
        from psycopg2 import pool as pg_pool

        from tests.integration.conftest import integration_database_url

        url = integration_database_url()
        _drop_role_if_exists(admin_conn, OUTSIDER_ROLE)
        with admin_conn.cursor() as cur:
            cur.execute(f'CREATE ROLE "{OUTSIDER_ROLE}" LOGIN NOSUPERUSER')
            cur.execute(f'GRANT USAGE ON SCHEMA public TO "{OUTSIDER_ROLE}"')

        parsed = urlparse(url)
        outsider_url = url.replace(
            f"{parsed.scheme}://{parsed.netloc}",
            f"{parsed.scheme}://{OUTSIDER_ROLE}@{parsed.hostname}:{parsed.port or 5432}",
        )
        try:
            created = pg_pool.ThreadedConnectionPool(minconn=1, maxconn=2, dsn=outsider_url)
        except psycopg2.Error:
            _drop_role_if_exists(admin_conn, OUTSIDER_ROLE)
            pytest.skip("cannot connect as a secondary role on this database")

        yield created

        created.closeall()
        _drop_role_if_exists(admin_conn, OUTSIDER_ROLE)

    def test_the_migration_grants_membership_to_the_connecting_role(self, own_conn):
        """The role the tests connect as must be able to SET ROLE."""
        with own_conn.cursor() as cur:
            cur.execute("SELECT pg_has_role(current_user, %s, 'MEMBER')", (STUDENT_DB_ROLE,))
            assert cur.fetchone()[0] is True, (
                f"the connecting role is not a member of {STUDENT_DB_ROLE}; "
                "migration 017 did not grant it"
            )

    def test_a_non_member_gets_an_actionable_error_not_a_raw_db_error(
        self, outsider_pool, monkeypatch
    ):
        """Fail closed, and say exactly what to run."""
        monkeypatch.setattr(database, "db_pool", outsider_pool)
        with pytest.raises(StudentRoleUnavailable) as exc:
            with student_cursor("stu-anyone") as cur:
                cur.execute("SELECT 1")
        message = str(exc.value)
        assert f"GRANT {STUDENT_DB_ROLE} TO" in message
        assert "DATABASE_URL" in message

    def test_a_non_member_cannot_read_student_rows_anyway(self, outsider_pool, two_students):
        """Belt and braces: the grant is missing, so is the table privilege."""
        conn = outsider_pool.getconn()
        try:
            cur = conn.cursor()
            with pytest.raises(psycopg2.Error):
                cur.execute("SELECT * FROM student_sources")
            conn.rollback()
        finally:
            outsider_pool.putconn(conn)
