"""
Integration tests — magic-link sign-in (spec §6, D-003), real database.

A magic link is a bearer credential: whoever holds it *is* signed in as that
user. So the properties worth pinning are the ones that keep it from being
worth stealing, and each is tested against the real table rather than a mock,
because every one of them is enforced by SQL.

  single use      the link works once; a replay is refused
  short life      an expired link is refused
  hashed at rest  a database dump is not a dump of live sessions
  no oracle       the request endpoint answers identically for an address
                  with an account and one without
  same gate       a disabled account cannot sign in this way either, which
                  is the whole reason `_issue_session` was extracted rather
                  than copied
"""

import hashlib
import re
from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

import config
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture


@pytest.fixture
def email_enabled():
    with patch.object(config, "FEATURE_EMAIL_NOTIFICATIONS", True), patch.object(
        config, "RESEND_API_KEY", "test-key"
    ):
        yield


@pytest.fixture
def account(own_conn):  # noqa: F811
    uid = make_user_id()
    email = f"{uid}@example.edu"
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
            (uid, "Magic Student", email),
        )
    own_conn.commit()
    yield uid, email
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


def _request_link(client, email):
    """Ask for a link; return the token that was emailed."""
    captured = {}

    def fake_send(to_email, subject, html_content):
        captured["to"] = to_email
        captured["html"] = html_content

    with patch("core.email.send_email", fake_send):
        resp = client.post("/api/v1/auth/magic-link", json={"email": email})

    match = re.search(r"token=([A-Za-z0-9_\-]+)", captured.get("html", ""))
    return resp, (match.group(1) if match else None)


class TestRequesting:
    def test_a_known_address_gets_a_link(self, client, email_enabled, account):
        _uid, email = account
        resp, token = _request_link(client, email)
        assert resp.status_code == 200
        assert token, "no sign-in link was emailed"

    def test_an_unknown_address_gets_an_identical_answer(
        self, client, email_enabled, account
    ):
        """The reason this endpoint cannot be helpful.

        A different answer for a known address turns the form into a test
        for which of your users exist, which is worth more to an attacker
        than any single link.
        """
        _uid, email = account
        known, _ = _request_link(client, email)
        unknown, unknown_token = _request_link(client, "nobody-at-all@example.edu")

        assert known.status_code == unknown.status_code
        assert known.get_json() == unknown.get_json()
        assert unknown_token is None, "a link was sent for an address with no account"

    def test_it_is_refused_when_the_deployment_cannot_send_email(self, client, account):
        """Saying so beats accepting the request and sending nothing, which
        is indistinguishable from a lost message."""
        _uid, email = account
        with patch.object(config, "FEATURE_EMAIL_NOTIFICATIONS", False):
            resp = client.post("/api/v1/auth/magic-link", json={"email": email})
        assert resp.status_code == 503

    def test_a_malformed_address_is_rejected(self, client, email_enabled):
        resp = client.post("/api/v1/auth/magic-link", json={"email": "not-an-email"})
        assert resp.status_code == 400


class TestTheTokenAtRest:
    def test_it_is_stored_hashed_not_in_plain_text(
        self, client, email_enabled, account, own_conn  # noqa: F811
    ):
        """password_resets stores its tokens in plain text. That is not
        copied here: a table of live magic links is a table of live
        sessions."""
        uid, email = account
        _resp, token = _request_link(client, email)

        with own_conn.cursor() as cur:
            cur.execute("SELECT token_hash FROM magic_link_tokens WHERE user_id = %s", (uid,))
            stored = cur.fetchone()[0]

        assert stored != token
        assert stored == hashlib.sha256(token.encode()).hexdigest()
        assert len(stored) == 64


class TestExchanging:
    def test_it_mints_a_session(self, client, email_enabled, account):
        _uid, email = account
        _resp, token = _request_link(client, email)

        resp = client.post("/api/v1/auth/magic-link/consume", json={"token": token})
        body = resp.get_json()

        assert resp.status_code == 200
        assert body["token"] and body["refresh_token"]
        assert body["role"] == "student"
        assert body["email"] == email

    def test_a_link_works_exactly_once(self, client, email_enabled, account):
        _uid, email = account
        _resp, token = _request_link(client, email)

        assert client.post("/api/v1/auth/magic-link/consume", json={"token": token}).status_code == 200

        second = client.post("/api/v1/auth/magic-link/consume", json={"token": token})
        assert second.status_code == 400
        assert "already been used" in second.get_json()["error"]

    def test_an_expired_link_is_refused(
        self, client, email_enabled, account, own_conn  # noqa: F811
    ):
        uid, email = account
        _resp, token = _request_link(client, email)

        with own_conn.cursor() as cur:
            cur.execute(
                "UPDATE magic_link_tokens SET expires_at = %s WHERE user_id = %s",
                (datetime.utcnow() - timedelta(minutes=1), uid),
            )
        own_conn.commit()

        resp = client.post("/api/v1/auth/magic-link/consume", json={"token": token})
        assert resp.status_code == 400
        assert "expired" in resp.get_json()["error"]

    def test_an_invented_token_is_refused(self, client):
        resp = client.post(
            "/api/v1/auth/magic-link/consume", json={"token": "nothing-like-a-real-token"}
        )
        assert resp.status_code == 400

    def test_a_missing_token_is_refused(self, client):
        assert client.post("/api/v1/auth/magic-link/consume", json={}).status_code == 400

    def test_a_disabled_account_cannot_sign_in_through_this_door(
        self, client, email_enabled, account, own_conn  # noqa: F811
    ):
        """The reason `_issue_session` was extracted from signin rather than
        copied. A second set of these checks would be a privilege bug
        waiting for someone to update one and not the other.
        """
        uid, email = account
        _resp, token = _request_link(client, email)

        with own_conn.cursor() as cur:
            cur.execute(
                "UPDATE users SET account_status = 'disabled' WHERE user_id = %s", (uid,)
            )
        own_conn.commit()

        resp = client.post("/api/v1/auth/magic-link/consume", json={"token": token})
        assert resp.status_code == 403
        assert "disabled" in resp.get_json()["error"].lower()


class TestSigninMethods:
    def test_it_reports_magic_link_off_when_email_is_off(self, client):
        with patch.object(config, "FEATURE_EMAIL_NOTIFICATIONS", False):
            body = client.get("/api/v1/auth/signin-methods").get_json()
        assert body["magic_link"] is False
        assert body["password"] is True

    def test_it_reports_magic_link_on_when_email_is_configured(self, client, email_enabled):
        body = client.get("/api/v1/auth/signin-methods").get_json()
        assert body["magic_link"] is True

    def test_email_on_but_no_api_key_still_reports_off(self, client):
        """A flag without the credential behind it is not a working method."""
        with patch.object(config, "FEATURE_EMAIL_NOTIFICATIONS", True), patch.object(
            config, "RESEND_API_KEY", None
        ):
            body = client.get("/api/v1/auth/signin-methods").get_json()
        assert body["magic_link"] is False
