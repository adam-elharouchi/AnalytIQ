"""
Integration tests — deleting an account removes everything (D-049, D-050).

Spec §12: "Delete account removes every row and every stored file for that
user." Apple adds that an app which lets people sign up must let them delete
the account inside it. Before N1 the endpoint removed the rows and never the
files: ``storage.delete_student_files`` existed and nothing called it.

These run against a real database and a real sign-in, mocking only storage,
the one thing that leaves the machine:

  rows and files   a delete removes the account's rows and asks storage to
                   remove the account's files
  files first      if storage cannot be cleared, nothing is deleted
  recent sign-in   a token from a sign-in minutes ago stands in for the
                   password — that is how a magic-link student deletes
  refresh is not   a token minted by /refresh never counts as recent, or a
  a sign-in        stolen refresh token would delete the account unchallenged
"""

import time
from unittest.mock import patch

import bcrypt
import pytest

import config
from core.auth import create_jwt_token
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture

_PW = "a-long-enough-password"


@pytest.fixture
def account(own_conn):  # noqa: F811
    """A password account with one scan, committed so the app's pool sees it."""
    uid = make_user_id()
    email = f"{uid}@example.edu"
    pw_hash = bcrypt.hashpw(_PW.encode(), bcrypt.gensalt(rounds=4)).decode()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role, password_hash) "
            "VALUES (%s, %s, %s, 'student', %s)",
            (uid, "Deleting Student", email, pw_hash),
        )
        cur.execute(
            "INSERT INTO student_sources (user_id, title) VALUES (%s, 'Week 3 slides')",
            (uid,),
        )
    own_conn.commit()
    yield uid, email
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


def _sign_in(client, email):
    resp = client.post("/api/users/signin", json={"email": email, "password": _PW})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _bearer(token):
    return {"Authorization": f"Bearer {token}"}


def _exists(own_conn, uid):  # noqa: F811
    own_conn.rollback()  # see the app's commits, not a stale snapshot
    with own_conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM users WHERE user_id = %s", (uid,))
        users = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM student_sources WHERE user_id = %s", (uid,))
        sources = cur.fetchone()[0]
    return users, sources


class TestEverythingGoes:
    def test_rows_and_files_are_both_removed(self, client, own_conn, account):  # noqa: F811
        uid, email = account
        token = _sign_in(client, email)["token"]

        with patch("core.storage.delete_student_files", return_value=3) as files:
            resp = client.delete(
                "/api/users/delete", headers=_bearer(token), json={"password": _PW}
            )

        assert resp.status_code == 200, resp.get_json()
        files.assert_called_once_with(uid)
        assert _exists(own_conn, uid) == (0, 0)

    def test_nothing_is_deleted_when_the_files_cannot_be(
        self, client, own_conn, account  # noqa: F811
    ):
        """Files first. The other order reports a clean delete and leaves
        photos nobody owns and nobody can find."""
        uid, email = account
        token = _sign_in(client, email)["token"]

        with patch("core.storage.delete_student_files", return_value=-1):
            resp = client.delete(
                "/api/users/delete", headers=_bearer(token), json={"password": _PW}
            )

        assert resp.status_code == 503
        assert _exists(own_conn, uid) == (1, 1)


class TestRecentSignIn:
    def test_a_fresh_sign_in_needs_no_password(self, client, own_conn, account):  # noqa: F811
        """How a student who signs in by magic link deletes: both sign-in
        paths go through _issue_session, which stamps auth_time."""
        uid, email = account
        token = _sign_in(client, email)["token"]

        with patch("core.storage.delete_student_files", return_value=0):
            resp = client.delete("/api/users/delete", headers=_bearer(token), json={})

        assert resp.status_code == 200, resp.get_json()
        assert _exists(own_conn, uid) == (0, 0)

    def test_a_wrong_password_is_refused_even_just_after_signing_in(
        self, client, own_conn, account  # noqa: F811
    ):
        """The recent sign-in stands in for a *blank* password only. Found by
        trying it in a browser: a typed, wrong password was ignored because
        the sign-in was fresh, and the account was deleted."""
        uid, email = account
        token = _sign_in(client, email)["token"]

        with patch("core.storage.delete_student_files", return_value=0):
            resp = client.delete(
                "/api/users/delete", headers=_bearer(token), json={"password": "not-it"}
            )

        assert resp.status_code == 403
        assert _exists(own_conn, uid) == (1, 1)

    def test_a_refreshed_token_is_not_a_sign_in(self, client, own_conn, account):  # noqa: F811
        uid, email = account
        refresh = _sign_in(client, email)["refresh_token"]
        resp = client.post("/api/users/refresh", json={"refresh_token": refresh})
        assert resp.status_code == 200
        refreshed = resp.get_json()["token"]

        with patch("core.storage.delete_student_files", return_value=0):
            resp = client.delete("/api/users/delete", headers=_bearer(refreshed), json={})

        assert resp.status_code == 400
        assert _exists(own_conn, uid) == (1, 1)

    def test_an_old_sign_in_needs_the_password(self, client, own_conn, account):  # noqa: F811
        uid, _email = account
        stale = time.time() - (config.ACCOUNT_DELETE_REAUTH_MINUTES * 60 + 5)
        token = create_jwt_token(uid, role="student", auth_time=stale)

        with patch("core.storage.delete_student_files", return_value=0):
            resp = client.delete("/api/users/delete", headers=_bearer(token), json={})

        assert resp.status_code == 400
        assert _exists(own_conn, uid) == (1, 1)

    def test_an_impersonator_is_never_fresh(self, client, own_conn, account):  # noqa: F811
        """A superadmin impersonating a student did not prove they are that
        student, and this is the action that cannot be undone."""
        uid, _email = account
        token = create_jwt_token(
            uid, role="student", impersonator_id="someone-else", auth_time=time.time()
        )

        with patch("core.storage.delete_student_files", return_value=0):
            resp = client.delete("/api/users/delete", headers=_bearer(token), json={})

        assert resp.status_code == 400
        assert _exists(own_conn, uid) == (1, 1)

    def test_a_wrong_password_does_not_sign_you_out(
        self, client, own_conn, account  # noqa: F811
    ):
        """403, not 401: every client reads 401 as an expired session."""
        uid, email = account
        stale = time.time() - 3600
        token = create_jwt_token(uid, role="student", auth_time=stale)

        resp = client.delete(
            "/api/users/delete", headers=_bearer(token), json={"password": "not-it"}
        )

        assert resp.status_code == 403
        assert _exists(own_conn, uid) == (1, 1)
