"""
Integration test — every source status the application writes is one the
database will actually accept.

This file exists because of a specific failure. Phase 4b's solve mode wrote
``status = 'solving'``, which migration 016's CHECK constraint did not allow.
Against a real database that raises check_violation, aborts the transaction
and turns POST /sources/<id>/solve into a 500 — so solve mode could not work
in production at all.

Every test passed. The route tests mock the cursor, and a MagicMock accepts
any SQL you hand it; the Phase 4b integration tests inserted rows directly
rather than going through the route. Nothing in 1500 tests touched the
constraint.

So the lesson is not "add a test for 'solving'" — it is that a mocked cursor
proves nothing about whether SQL is valid. This test asserts the live
constraint against ``core.student_db.SOURCE_STATUSES``, the single declared
list the application writes from, in both directions:

  * every status the application uses is accepted, and
  * a status the application does not use is rejected, so the constraint has
    not quietly been widened to ``CHECK (true)``.

Requires a disposable database (TEST_DATABASE_URL, or a local DATABASE_URL);
skipped otherwise, like the rest of the integration tier.
"""

import psycopg2
import pytest

from core.student_db import SOURCE_STATUSES
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture


@pytest.fixture
def a_source(own_conn):  # noqa: F811
    """One user with one source, removed afterwards."""
    uid = make_user_id()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
            (uid, "Status", f"{uid}@example.edu"),
        )
        cur.execute(
            "INSERT INTO student_sources (id, user_id, mode) VALUES (%s, %s, 'problem')",
            (f"{uid}_src", uid),
        )
    own_conn.commit()
    yield own_conn, f"{uid}_src"
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


@pytest.mark.parametrize("status", SOURCE_STATUSES)
def test_the_database_accepts_every_status_the_app_writes(a_source, status):
    conn, source_id = a_source
    with conn.cursor() as cur:
        cur.execute("UPDATE student_sources SET status = %s WHERE id = %s", (status, source_id))
    conn.commit()
    with conn.cursor() as cur:
        cur.execute("SELECT status FROM student_sources WHERE id = %s", (source_id,))
        assert cur.fetchone()[0] == status


def test_solving_specifically_is_accepted(a_source):
    """The one that was broken. Named so a regression is unmistakable."""
    conn, source_id = a_source
    with conn.cursor() as cur:
        cur.execute("UPDATE student_sources SET status = 'solving' WHERE id = %s", (source_id,))
    conn.commit()


def test_an_unknown_status_is_still_rejected(a_source):
    """Guards against 'fixing' the constraint by removing it.

    Two details learned the hard way while writing this:

      * the value must be at most 20 characters, or VARCHAR(20) raises
        StringDataRightTruncation first and the test passes for the wrong
        reason — it would then still pass with no CHECK constraint at all;
      * a failed statement aborts the whole transaction, and this connection
        is shared with the rest of the integration tier. Without the
        savepoint, every later test in the session dies with
        InFailedSqlTransaction. That is exactly the teardown bug this suite
        hit in Phase 1.
    """
    conn, source_id = a_source
    with conn.cursor() as cur:
        cur.execute("SAVEPOINT before_bad_status")
        with pytest.raises(psycopg2.errors.CheckViolation):
            cur.execute(
                "UPDATE student_sources SET status = %s WHERE id = %s",
                ("bogus", source_id),
            )
        cur.execute("ROLLBACK TO SAVEPOINT before_bad_status")
    conn.commit()


def test_the_constraint_and_the_application_list_agree_exactly(own_conn):  # noqa: F811
    """Read the live CHECK and compare it with SOURCE_STATUSES.

    Stronger than the round-trip tests above: those would still pass if the
    constraint allowed extra values nobody uses. This fails if the two lists
    drift in either direction.
    """
    import re

    with own_conn.cursor() as cur:
        cur.execute(
            "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
            "WHERE conname = 'student_sources_status_check'"
        )
        row = cur.fetchone()

    assert row is not None, "the status CHECK constraint is missing entirely"
    in_db = set(re.findall(r"'([a-z_]+)'", row[0]))
    assert in_db == set(SOURCE_STATUSES), (
        f"the database allows {sorted(in_db)} but the application declares "
        f"{sorted(SOURCE_STATUSES)} — write a migration, or fix SOURCE_STATUSES"
    )
