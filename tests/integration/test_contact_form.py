"""
Integration tests — a message sent from /support reaches somebody (D-071).

The support page is the Support URL in both stores, and its form is the only
way in until SUPPORT_EMAIL is set. The endpoint had no test at all. These use
a real database because the claim is that the message is stored and can be
read back in the superadmin dashboard, which a mocked cursor cannot show.
"""

import uuid

import pytest

from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture


@pytest.fixture
def sender(own_conn):  # noqa: F811
    email = f"inttest_{uuid.uuid4().hex[:12]}@example.edu"
    yield email
    own_conn.rollback()
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM contact_submissions WHERE email = %s", (email,))
    own_conn.commit()


def _message(sender):
    return {
        "name": "Locked Out",
        "email": sender,
        "subject": "Signing in",
        "message": "The link never arrives.\nI have tried twice.",
    }


def test_a_signed_out_message_can_be_read_in_the_dashboard(client, sender):
    """Someone who cannot sign in is the likeliest person to write."""
    assert client.post("/api/v1/contact", json=_message(sender)).status_code == 201

    admin = {"X-Test-User-ID": "inttest_admin", "X-Test-User-Role": "superadmin"}
    listed = client.get("/api/superadmin/contact-submissions", headers=admin)
    assert listed.status_code == 200, listed.get_json()
    mine = [m for m in listed.get_json()["submissions"] if m["email"] == sender]
    assert len(mine) == 1
    assert mine[0]["message"] == "The link never arrives.\nI have tried twice."
    assert mine[0]["subject"] == "Signing in"
    assert mine[0]["user_id"] is None


def test_an_expired_session_does_not_block_the_message(client, sender):
    """The page sends whatever token it has; a stale one must not matter."""
    resp = client.post(
        "/api/v1/contact",
        headers={"Authorization": "Bearer not-a-real-token"},
        json=_message(sender),
    )
    assert resp.status_code == 201


@pytest.mark.parametrize("field", ["name", "email", "subject", "message"])
def test_an_incomplete_message_is_refused(client, sender, field):
    resp = client.post("/api/v1/contact", json={**_message(sender), field: ""})
    assert resp.status_code == 400
