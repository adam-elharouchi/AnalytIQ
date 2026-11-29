"""
Integration — the App Review demo account (N6, D-070) on a real database.

The reviewer must land in a working account with a deck to look at, built
without any AI call. The script must never touch an account that already
exists.
"""

import uuid

import pytest

from services.student import review_account
from services.student.review_account import AccountExists, create_review_account
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)


@pytest.fixture
def conn(pool):  # noqa: F811
    c = pool.getconn()
    yield c
    # Remove what the test created: other tests count platform-wide totals
    # (the analytics layer), and leftover cards change them.
    c.rollback()
    with c.cursor() as cur:
        cur.execute("DELETE FROM users WHERE email LIKE 'review-%%@example.test'")
    c.commit()
    pool.putconn(c)


def _email():
    return f"review-{uuid.uuid4().hex[:8]}@example.test"


def test_the_reviewer_gets_a_ready_deck_they_can_open(client, conn):
    user_id = create_review_account(conn, _email(), "a-test-password-1")
    headers = {"X-Test-User-ID": user_id, "X-Test-User-Role": "student"}
    sources = client.get("/api/v1/student/sources", headers=headers).get_json()["sources"]
    assert [(s["status"], s["cards"], s["exercises"]) for s in sources] == [("ready", 4, 2)]
    deck = client.get(
        f"/api/v1/student/sources/{sources[0]['id']}/deck", headers=headers
    ).get_json()
    assert len(deck["cards"]) == 4 and deck["cards"][0]["page_no"] == 1


def test_an_existing_email_is_refused_and_left_alone(conn):
    email = _email()
    create_review_account(conn, email, "a-test-password-1")
    with pytest.raises(AccountExists):
        create_review_account(conn, email.upper(), "another-password")
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM users WHERE lower(email) = %s", (email,))
        assert cur.fetchone()[0] == 1


def test_every_quote_is_really_on_the_demo_page():
    """The app's rule for every card (phase 3): the quote is found in the page text."""
    quotes = [q for _, _, q in review_account.CARDS] + [
        e["source_quote"] for e in review_account.EXERCISES
    ]
    assert all(q in review_account.PAGE_TEXT for q in quotes)
