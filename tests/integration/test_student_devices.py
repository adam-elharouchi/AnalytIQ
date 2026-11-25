"""
Integration tests — registering a phone for notifications (N1, D-054).

Real database, real RLS. The property that matters most is the handover:
one phone, one destination. If Alice signs out and Bob signs in on the same
phone, Alice's notifications must stop arriving there — and Bob cannot even
see Alice's row to remove it, which is why migration 024 has a function.
"""

import psycopg2
import pytest

from tests.integration.conftest import integration_database_url, make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture

DEVICES = "/api/v1/student/devices"


@pytest.fixture
def two_students(own_conn):  # noqa: F811
    ids = [make_user_id(), make_user_id()]
    with own_conn.cursor() as cur:
        for uid in ids:
            cur.execute(
                "INSERT INTO users (user_id, name, email, role) VALUES (%s, 'S', %s, 'student')",
                (uid, f"{uid}@example.edu"),
            )
    own_conn.commit()
    yield ids
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = ANY(%s)", (ids,))
    own_conn.commit()


def _as(uid):
    return {"X-Test-User-ID": uid, "X-Test-User-Role": "student"}


def _owners(own_conn, token):  # noqa: F811
    own_conn.rollback()
    with own_conn.cursor() as cur:
        cur.execute("SELECT user_id FROM student_devices WHERE push_token = %s", (token,))
        return [r[0] for r in cur.fetchall()]


def test_a_phone_registers(client, own_conn, two_students):  # noqa: F811
    alice, _bob = two_students
    resp = client.post(
        DEVICES,
        headers=_as(alice),
        json={"platform": "ios", "push_token": "ExpoPushToken[a1]", "app_version": "1.0.0"},
    )
    assert resp.status_code == 200, resp.get_json()
    assert _owners(own_conn, "ExpoPushToken[a1]") == [alice]


def test_registering_again_refreshes_rather_than_duplicates(
    client, own_conn, two_students  # noqa: F811
):
    alice, _bob = two_students
    body = {"platform": "ios", "push_token": "ExpoPushToken[a2]", "app_version": "1.0.0"}
    first = client.post(DEVICES, headers=_as(alice), json=body).get_json()["id"]
    body["app_version"] = "1.1.0"
    second = client.post(DEVICES, headers=_as(alice), json=body).get_json()["id"]
    assert first == second
    own_conn.rollback()
    with own_conn.cursor() as cur:
        cur.execute("SELECT app_version FROM student_devices WHERE id = %s", (first,))
        assert cur.fetchone()[0] == "1.1.0"


def test_a_phone_handed_on_stops_notifying_its_old_owner(
    client, own_conn, two_students  # noqa: F811
):
    alice, bob = two_students
    token = "ExpoPushToken[shared]"
    client.post(DEVICES, headers=_as(alice), json={"platform": "ios", "push_token": token})
    resp = client.post(DEVICES, headers=_as(bob), json={"platform": "ios", "push_token": token})
    assert resp.status_code == 200, resp.get_json()
    assert _owners(own_conn, token) == [bob]


def test_a_handover_takes_only_that_token(client, own_conn, two_students):  # noqa: F811
    """The function removes another account's row for the token presented —
    not Alice's other phones."""
    alice, bob = two_students
    client.post(DEVICES, headers=_as(alice), json={"platform": "ios", "push_token": "T-phone"})
    client.post(DEVICES, headers=_as(alice), json={"platform": "ios", "push_token": "T-ipad"})
    client.post(DEVICES, headers=_as(bob), json={"platform": "ios", "push_token": "T-phone"})
    assert _owners(own_conn, "T-ipad") == [alice]


def test_signing_out_cannot_remove_someone_elses_phone(
    client, own_conn, two_students  # noqa: F811
):
    """DELETE runs under RLS: Bob naming Alice's token removes nothing."""
    alice, bob = two_students
    client.post(DEVICES, headers=_as(alice), json={"platform": "android", "push_token": "T-a"})
    resp = client.delete(DEVICES, headers=_as(bob), json={"push_token": "T-a"})
    assert resp.status_code == 200
    assert resp.get_json()["removed"] == 0
    assert _owners(own_conn, "T-a") == [alice]


def test_signing_out_removes_your_own(client, own_conn, two_students):  # noqa: F811
    alice, _bob = two_students
    client.post(DEVICES, headers=_as(alice), json={"platform": "android", "push_token": "T-b"})
    resp = client.delete(DEVICES, headers=_as(alice), json={"push_token": "T-b"})
    assert resp.get_json()["removed"] == 1
    assert _owners(own_conn, "T-b") == []


def test_deleting_the_account_removes_its_phones(client, own_conn, two_students):  # noqa: F811
    alice, _bob = two_students
    client.post(DEVICES, headers=_as(alice), json={"platform": "ios", "push_token": "T-gone"})
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (alice,))
    own_conn.commit()
    assert _owners(own_conn, "T-gone") == []


@pytest.mark.parametrize(
    "body",
    [
        {"platform": "windows", "push_token": "x"},
        {"platform": "ios"},
        {"platform": "ios", "push_token": "x" * 513},
    ],
)
def test_bad_registrations_are_refused(client, two_students, body):
    alice, _bob = two_students
    assert client.post(DEVICES, headers=_as(alice), json=body).status_code == 400


def test_the_claim_function_does_nothing_without_a_caller(db_conn):
    """Run as student_api with app.user_id unset, the function must refuse
    rather than treat every row as 'someone else's' and delete the lot."""
    conn = psycopg2.connect(integration_database_url())
    try:
        with conn.cursor() as cur:
            cur.execute("SET ROLE student_api")
            with pytest.raises(psycopg2.Error):
                cur.execute("SELECT student_claim_push_token('anything')")
    finally:
        conn.rollback()
        conn.close()
