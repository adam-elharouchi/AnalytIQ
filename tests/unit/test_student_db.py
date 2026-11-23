"""
tests/unit/test_student_db.py — the code-layer half of student isolation.

These tests need no database: they cover the guard that decides whether a query
is allowed to run at all. The database half — that the RLS policies actually
deny a cross-account read — is in tests/integration/test_student_isolation.py.
"""

from unittest.mock import MagicMock, patch

import pytest

from core import student_db
from core.student_db import STUDENT_DB_ROLE, StudentIsolationError, student_cursor


class TestResolveUserId:
    def test_explicit_user_id_is_used(self):
        assert student_db._resolve_user_id("stu-1") == "stu-1"

    def test_surrounding_whitespace_is_stripped(self):
        assert student_db._resolve_user_id("  stu-1  ") == "stu-1"

    @pytest.mark.parametrize("bad", [None, "", "   ", 0, 123, [], {}])
    def test_anything_that_is_not_a_user_id_is_refused(self, bad):
        with pytest.raises(StudentIsolationError):
            student_db._resolve_user_id(bad)

    def test_outside_a_request_there_is_no_implicit_user(self):
        """No ambient default: a background job must say who it is acting for."""
        with pytest.raises(StudentIsolationError):
            student_db._resolve_user_id()


class TestRoleConstant:
    def test_role_matches_the_migration(self):
        assert STUDENT_DB_ROLE == "student_api"

    def test_role_is_a_safe_sql_identifier(self):
        """It is interpolated into SQL, so this is a structural guarantee."""
        assert student_db._SAFE_IDENTIFIER.match(STUDENT_DB_ROLE)


class TestCursorLifecycle:
    """Checks the transaction bookkeeping with a fake pool."""

    @pytest.fixture
    def fake_pool(self):
        conn = MagicMock()
        pool = MagicMock()
        pool.getconn.return_value = conn
        with patch.object(student_db.database, "db_pool", pool):
            yield pool, conn

    def test_sets_role_then_user_before_yielding(self, fake_pool):
        pool, conn = fake_pool
        cur = conn.cursor.return_value
        with student_cursor("stu-1"):
            pass
        first, second = cur.execute.call_args_list[0], cur.execute.call_args_list[1]
        assert f"SET LOCAL ROLE {STUDENT_DB_ROLE}" in first.args[0]
        assert "set_config" in second.args[0]
        assert second.args[1] == ("stu-1",)

    def test_commits_on_clean_exit(self, fake_pool):
        pool, conn = fake_pool
        with student_cursor("stu-1"):
            pass
        conn.commit.assert_called_once()

    def test_rolls_back_when_commit_is_false(self, fake_pool):
        pool, conn = fake_pool
        with student_cursor("stu-1", commit=False):
            pass
        conn.rollback.assert_called_once()
        conn.commit.assert_not_called()

    def test_rolls_back_and_reraises_on_error(self, fake_pool):
        pool, conn = fake_pool
        with pytest.raises(ValueError):
            with student_cursor("stu-1"):
                raise ValueError("boom")
        conn.rollback.assert_called()
        conn.commit.assert_not_called()

    def test_connection_is_returned_to_the_pool_even_on_error(self, fake_pool):
        pool, conn = fake_pool
        with pytest.raises(ValueError):
            with student_cursor("stu-1"):
                raise ValueError("boom")
        pool.putconn.assert_called_once_with(conn)

    def test_no_connection_is_taken_when_the_user_id_is_missing(self, fake_pool):
        """Fail before touching the pool, not after."""
        pool, _conn = fake_pool
        with pytest.raises(StudentIsolationError):
            with student_cursor(None):
                pass
        pool.getconn.assert_not_called()
