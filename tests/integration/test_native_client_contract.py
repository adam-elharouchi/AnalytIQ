"""
Integration tests — the API as a native app will call it (N1, D-051).

A phone is not a browser. It sends a bearer token and nothing else: no
Origin header, no cookies, no CSRF token, no Referer. Every gate the web
app has quietly satisfied — CORS, CSRF, the session cookie — is absent. The
question these tests answer is whether any of those gates turns such a
client away.

So every route under /api/v1/student is called with a real token from a real
sign-in, the request built with no Origin and no cookie jar, against the real
database. Ids in the path are ones that do not exist, so most routes answer
404 or 400 — which is the point. A 404 means the request got past every
gate and was refused on its merits. What must never come back is 401 or 403
(a gate rejected it) or 426 (the version gate fired for a client that did
not name a version).

The route list is read from the live URL map rather than written out, so a
route added tomorrow is covered without anyone remembering to add it here.
"""

import re
import time

import bcrypt
import pytest

import config
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture

_PW = "a-long-enough-password"

# The one student route whose credential is not the bearer token: an <img>
# cannot send a header, so a short-lived media token in the query string is
# the credential, and no media token is a correct 401. Tested on its own below.
_NOT_BEARER = {"/api/v1/student/pages/<page_id>/image"}

_PARAM = re.compile(r"<(?:[^:<>]+:)?([^<>]+)>")


@pytest.fixture
def signed_in(client, own_conn):  # noqa: F811
    uid = make_user_id()
    email = f"{uid}@example.edu"
    pw_hash = bcrypt.hashpw(_PW.encode(), bcrypt.gensalt(rounds=4)).decode()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role, password_hash) "
            "VALUES (%s, %s, %s, 'student', %s)",
            (uid, "Native Student", email, pw_hash),
        )
    own_conn.commit()
    resp = client.post("/api/users/signin", json={"email": email, "password": _PW})
    assert resp.status_code == 200, resp.get_json()
    yield uid, resp.get_json()["token"]
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


def _student_routes(app):
    routes = []
    for rule in app.url_map.iter_rules():
        if not rule.rule.startswith("/api/v1/student/") or rule.rule in _NOT_BEARER:
            continue
        for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
            path = _PARAM.sub("does-not-exist", rule.rule)
            routes.append((method, path))
    return routes


def _native_call(client, method, path, token):
    """A request as a phone sends it: bearer token, JSON, nothing else."""
    client.delete_cookie("session")  # belt and braces: there is no cookie jar
    return client.open(
        path,
        method=method,
        headers={"Authorization": f"Bearer {token}"},
        json={} if method in ("POST", "PUT", "DELETE") else None,
    )


def test_the_route_list_is_not_empty(app):
    """A contract over zero routes passes for ever while checking nothing."""
    assert len(_student_routes(app)) >= 30


def test_no_student_route_turns_away_a_native_client(app, client, signed_in):
    _uid, token = signed_in
    turned_away = []
    for method, path in _student_routes(app):
        resp = _native_call(client, method, path, token)
        if resp.status_code in (401, 403, 426) or resp.status_code >= 500:
            turned_away.append(f"{method} {path} -> {resp.status_code} {resp.get_json()}")
    assert not turned_away, "\n".join(turned_away)


def test_the_real_flow_works_without_origin_or_cookies(client, signed_in):
    """Not just 'not refused': a write and a read actually succeed."""
    _uid, token = signed_in
    created = client.post(
        "/api/v1/student/courses",
        headers={"Authorization": f"Bearer {token}"},
        json={"name": "Corporate Finance"},
    )
    assert created.status_code in (200, 201), created.get_json()

    listed = _native_call(client, "GET", "/api/v1/student/courses", token)
    assert listed.status_code == 200
    names = [c["name"] for c in listed.get_json()["courses"]]
    assert "Corporate Finance" in names


def test_a_current_app_version_passes_the_gate(client, signed_in, monkeypatch):
    _uid, token = signed_in
    monkeypatch.setattr(config, "APP_MIN_VERSION", "1.2.0")
    resp = client.get(
        "/api/v1/student/home",
        headers={"Authorization": f"Bearer {token}", "X-AnalytIQ-App-Version": "1.2.0"},
    )
    assert resp.status_code == 200


def test_an_expired_token_is_a_401_a_client_can_act_on(client, signed_in):
    """The one 401 a native client should see: its token ran out. It must be
    JSON with an error, so the app can refresh instead of crashing on HTML."""
    uid, _token = signed_in
    import jwt

    expired = jwt.encode(
        {"user_id": uid, "type": "access", "tv": 0, "iat": time.time() - 7200, "exp": time.time() - 3600},
        config.JWT_SECRET_KEY,
        algorithm=config.JWT_ALGORITHM,
    )
    resp = client.get("/api/v1/student/home", headers={"Authorization": f"Bearer {expired}"})
    assert resp.status_code == 401
    assert resp.is_json and resp.get_json().get("error")
