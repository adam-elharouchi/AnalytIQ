"""
tests/unit/test_rate_limit_keys.py — who a rate limit counts (D-052).

Every limit used to be counted per IP address. On campus Wi-Fi or a phone
network a whole class shares one address, so the limiter treated a room of
students as one very busy person: the fifth to sign up in a lecture was
refused for an hour, and one student's polling spent everyone's allowance.

  signed in      counted per account, from the verified token
  signing in     counted per IP *and* email, with a looser per-IP ceiling
  a bad token    counted per IP, exactly as before
"""

import time

import pytest

from core.auth import create_jwt_token, create_refresh_token
from core.extensions import limiter, rate_limit_key


@pytest.fixture
def limits_on(app):
    """The app fixture switches the limiter off; these tests need it on."""
    limiter.enabled = True
    limiter.reset()
    yield
    limiter.reset()
    limiter.enabled = False


def _key_for(app, headers):
    with app.test_request_context("/x", headers=headers):
        return rate_limit_key()


class TestTheKey:
    def test_a_signed_in_request_is_its_account(self, app):
        token = create_jwt_token("stu-1", role="student")
        assert _key_for(app, {"Authorization": f"Bearer {token}"}) == "user:stu-1"

    def test_two_students_on_one_network_are_two_keys(self, app):
        same_ip = {"CF-Connecting-IP": "10.0.0.1"}
        a = create_jwt_token("stu-a")
        b = create_jwt_token("stu-b")
        assert _key_for(app, {**same_ip, "Authorization": f"Bearer {a}"}) != _key_for(
            app, {**same_ip, "Authorization": f"Bearer {b}"}
        )

    def test_a_forged_token_cannot_borrow_an_account(self, app):
        """Signature verified: a token signed with the wrong key is just an IP."""
        import jwt

        forged = jwt.encode({"user_id": "victim", "type": "access", "exp": time.time() + 60}, "x" * 32)
        key = _key_for(app, {"Authorization": f"Bearer {forged}", "CF-Connecting-IP": "10.0.0.9"})
        assert key == "ip:10.0.0.9"

    def test_a_refresh_token_is_not_an_access_key(self, app):
        token = create_refresh_token("stu-1")
        key = _key_for(app, {"Authorization": f"Bearer {token}", "CF-Connecting-IP": "10.0.0.9"})
        assert key == "ip:10.0.0.9"

    def test_no_token_is_the_ip(self, app):
        assert _key_for(app, {"CF-Connecting-IP": "10.0.0.9"}) == "ip:10.0.0.9"


class TestAClassroom:
    """Fifteen students, one IP — the Hult pilot, on campus Wi-Fi."""

    ROOM = {"CF-Connecting-IP": "10.1.1.1"}

    def test_fifteen_students_can_all_sign_up(self, client, mock_db, limits_on):
        codes = [
            client.post(
                "/api/users/signup",
                headers=self.ROOM,
                json={"name": "S", "email": f"s{i}@example.edu", "password": "x" * 12},
            ).status_code
            for i in range(15)
        ]
        assert 429 not in codes, codes

    def test_one_student_retrying_is_still_limited(self, client, mock_db, limits_on):
        codes = [
            client.post(
                "/api/users/signup",
                headers=self.ROOM,
                json={"name": "S", "email": "same@example.edu", "password": "x" * 12},
            ).status_code
            for _ in range(6)
        ]
        assert codes[-1] == 429

    def test_many_addresses_from_one_machine_hit_the_ceiling(self, client, mock_db, limits_on):
        """Per IP+email alone would let one machine try unlimited addresses."""
        codes = [
            client.post(
                "/api/users/signin",
                headers=self.ROOM,
                json={"email": f"guess{i}@example.edu", "password": "x"},
            ).status_code
            for i in range(101)
        ]
        assert codes[-1] == 429
        assert 429 not in codes[:100]

    def test_one_busy_student_does_not_spend_the_rooms_allowance(
        self, client, mock_db, limits_on
    ):
        # require_auth runs before the route's limit, so the account must
        # really be signed in (active, token version 0) for a request to count.
        mock_db.cursor().fetchone.return_value = ("active", 0)
        busy = {**self.ROOM, "Authorization": f"Bearer {create_jwt_token('busy')}"}
        quiet = {**self.ROOM, "Authorization": f"Bearer {create_jwt_token('quiet')}"}
        # The solve route allows 60 an hour per account.
        for _ in range(61):
            last = client.post("/api/v1/student/sources/x/solve", headers=busy, json={})
        assert last.status_code == 429
        assert client.post("/api/v1/student/sources/x/solve", headers=quiet, json={}).status_code != 429
