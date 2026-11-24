"""
Student database access — the single choke point for every student query.

AnalytIQ Mobile (see AnalytIQ_Mobile_Spec.pdf) stores one student's scans,
cards and attempts in tables no other student may read. This module is the only
sanctioned way to reach them, and it enforces that ownership twice:

  1. **In code.** ``student_cursor()`` refuses to open at all without a
     ``user_id``. There is no "unscoped" variant and no flag to turn the check
     off, so a query that forgot who it was for fails loudly here rather than
     quietly returning somebody else's rows.

  2. **In the database.** Each transaction runs as the ``student_api`` role
     (``NOLOGIN``, ``NOBYPASSRLS``) with ``app.user_id`` set, so the Row Level
     Security policies from ``migrations/017_student_rls.sql`` apply. If the
     Python in (1) is ever wrong — a missing ``WHERE user_id = %s``, a mistaken
     join — Postgres still returns nothing. Verified by
     ``tests/integration/test_student_isolation.py``, which runs queries with no
     WHERE clause on purpose.

Why a dedicated connection rather than the request's ``g.db_conn``:
``SET LOCAL ROLE`` lasts for the transaction, so sharing the request connection
would drag the rest of the request — ``@require_auth``'s user lookup, the audit
log write — into the restricted role, where those tables are not granted. A
separate checkout keeps the two apart. It costs one extra pooled connection for
the life of the query, which is the right trade for not having to reason about
which statements in a request are privileged.

Usage::

    from core.student_db import student_cursor

    with student_cursor() as cur:                 # user_id from flask.g
        cur.execute("SELECT id, title FROM student_sources ORDER BY created_at DESC")
        rows = cur.fetchall()

The transaction commits on a clean exit and rolls back on any exception.
"""

import logging
import re
from contextlib import contextmanager

import psycopg2

from core import database

logger = logging.getLogger(__name__)

# Matches migrations/017_student_rls.sql. Not configurable: the policies name
# this role, so a mismatch would mean queries run privileged.
STUDENT_DB_ROLE = "student_api"

#: Every value `student_sources.status` may take, as the application writes
#: them. This exists because Phase 4b shipped a status the database's CHECK
#: constraint did not allow ('solving'), which made solve mode fail with a
#: 500 against a real database while every mocked route test passed.
#:
#: Two things keep it honest: `_set_source_status` rejects anything not in
#: here at the call site, and an integration test asserts the live constraint
#: accepts exactly these. Adding a status means adding it here *and* writing
#: a migration — the test fails until both are done.
SOURCE_STATUSES = (
    "uploaded",
    "extracting",
    "generating",
    "solving",
    "ready",
    "failed",
)

# The role is interpolated into SQL because PostgreSQL will not take an
# identifier as a bind parameter. It is a module constant, never user input,
# and this guard makes that structural rather than a matter of trust.
_SAFE_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
if not _SAFE_IDENTIFIER.match(STUDENT_DB_ROLE):  # pragma: no cover - constant
    raise RuntimeError(f"Unsafe STUDENT_DB_ROLE: {STUDENT_DB_ROLE!r}")


class StudentRoleUnavailable(RuntimeError):
    """Raised when the connecting role may not SET ROLE to the student role.

    This is a deployment problem, not a code problem, and it has exactly one
    cause: the role in DATABASE_URL is not a member of ``student_api``. It shows
    up when migration 017 was applied by one role (the Supabase SQL editor runs
    as ``postgres``) while the application connects as another (Supavisor's
    pooler role). The message carries the GRANT that fixes it, because the bare
    Postgres error — "permission denied to set role" — says nothing about what
    to do, and this would otherwise surface as every student request failing.
    """


class StudentIsolationError(RuntimeError):
    """Raised when a student query is attempted without an owning user_id.

    This is a programming error, not a user error: it means application code
    reached the student tables without establishing who is asking. It is
    deliberately not caught and converted to an empty result — a query with no
    owner should fail, visibly, in tests and in logs.
    """


def _resolve_user_id(user_id=None):
    """Return the owning user_id, or raise rather than guess.

    Falls back to ``flask.g.user_id``, which ``@require_auth`` sets from the
    verified JWT. Never falls back to anything else.
    """
    if user_id is None:
        try:
            from flask import g, has_request_context

            if has_request_context():
                user_id = getattr(g, "user_id", None)
        except Exception:  # pragma: no cover - flask always importable here
            user_id = None

    if not user_id or not isinstance(user_id, str) or not user_id.strip():
        raise StudentIsolationError(
            "student_cursor() requires a user_id: pass one explicitly or call "
            "it inside a @require_auth request. Refusing to query student "
            "tables without an owner."
        )
    return user_id.strip()


def _checkout():
    """Take a dedicated connection from the shared pool."""
    if database.db_pool is None:
        database.init_db_pool()
    return database.db_pool.getconn()


def _release(conn):
    """Return a connection to the pool, closing it if it is unusable."""
    if conn is None or database.db_pool is None:
        return
    try:
        database.db_pool.putconn(conn)
    except Exception:
        logger.error("Failed to return student connection to pool", exc_info=True)
        try:
            database.db_pool.putconn(conn, close=True)
        except Exception:
            pass


@contextmanager
def student_cursor(user_id=None, commit=True):
    """Yield a cursor scoped to one student, inside its own transaction.

    Args:
        user_id: the owning user. Defaults to ``flask.g.user_id``. Raises
            StudentIsolationError if neither is available.
        commit: commit on clean exit (default). Pass False for read-only work
            where a rollback is equally correct and slightly cheaper.

    Raises:
        StudentIsolationError: no owning user_id.
        psycopg2.Error: anything the database refuses, including a Row Level
            Security violation when code tries to write a row owned by someone
            else.
    """
    owner = _resolve_user_id(user_id)
    conn = _checkout()
    cur = None
    try:
        cur = conn.cursor()
        # Order matters: drop privileges first, then declare who we are. Both
        # are transaction-local, so returning this connection to the pool cannot
        # leak either to the next borrower.
        try:
            cur.execute(f"SET LOCAL ROLE {STUDENT_DB_ROLE}")
        except psycopg2.Error as exc:
            conn.rollback()
            raise StudentRoleUnavailable(
                f"This connection may not SET ROLE {STUDENT_DB_ROLE}, so student "
                f"queries cannot be isolated and will not be run. Grant it with:\n"
                f"    GRANT {STUDENT_DB_ROLE} TO <the role in DATABASE_URL>;\n"
                f"Original error: {exc}"
            ) from exc
        cur.execute("SELECT set_config('app.user_id', %s, true)", (owner,))
        yield cur
        if commit:
            conn.commit()
        else:
            conn.rollback()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        if cur is not None:
            try:
                cur.close()
            except Exception:
                pass
        _release(conn)


def student_rls_available(conn=None):
    """True when the student_api role exists and policies are in place.

    Used by the health endpoint and by tests to tell "RLS is off" apart from
    "the query found nothing". A deployment where this returns False is one
    where migration 017 has not run.
    """
    own_conn = conn is None
    try:
        if own_conn:
            conn = _checkout()
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (STUDENT_DB_ROLE,))
        has_role = cur.fetchone() is not None
        cur.execute(
            "SELECT count(*) FROM pg_policies "
            "WHERE schemaname = 'public' AND tablename LIKE 'student\\_%%'"
        )
        policy_count = cur.fetchone()[0]
        cur.close()
        return bool(has_role and policy_count > 0)
    except psycopg2.Error:
        logger.warning("Could not determine student RLS status", exc_info=True)
        return False
    finally:
        if own_conn:
            _release(conn)
