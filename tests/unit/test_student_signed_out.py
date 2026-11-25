"""
tests/unit/test_student_signed_out.py — a signed-out visitor reaches the sign-in
page instead of an error.

This file exists because of what the student app was missing. Every student
screen fetches through `authFetch` in static/js/api-helper.js, none of them
loads auth.js, and so no `requireAuth()` guard has ever run on that surface.
A 401 came back, the caller rendered its own "could not load" message, and the
visitor sat looking at an error with no way to sign in.

D-045 made that the front door: the root is the student app now, so the first
thing an signed-out person saw when they typed the domain was a red banner.

`apiClient` (static/js/api-client.js) has always done the right thing here.
The fix was to give authFetch the same behaviour, so these tests pin the parts
that are easy to undo by accident.
"""

import re

API_HELPER = "static/js/api-helper.js"
STUDENT_BASE = "templates/student/_base.html"


def _source(path):
    return open(path, encoding="utf-8").read()


def _function_body(source, name):
    """Return the body of a top-level `function name(...) { ... }`.

    Relies on the file's own formatting: top-level functions close with a brace
    in column zero. That is true throughout api-helper.js, and a reformat that
    broke it would fail loudly here rather than silently skip the assertions.
    """
    start = source.index(f"function {name}(")
    end = source.index("\n}", start)
    return source[start:end]


def test_the_student_shell_loads_the_file_that_guards_it():
    """The guard lives in api-helper.js, so the shell has to load it.

    Dropping the script tag would disable every assertion below without
    touching a line of JavaScript.
    """
    assert "api-helper.js" in _source(STUDENT_BASE)


def test_a_terminal_401_sends_the_visitor_to_sign_in():
    body = _function_body(_source(API_HELPER), "authFetch")
    assert "redirectToSignIn()" in body, (
        "authFetch no longer sends a signed-out visitor to sign in; they will "
        "get a raw 401 and whatever error the calling screen paints"
    )


def test_the_redirect_target_is_the_login_page():
    body = _function_body(_source(API_HELPER), "redirectToSignIn")
    assert "'/login" in body


def test_the_stale_session_is_cleared_before_redirecting():
    """Order matters, and getting it wrong is an infinite loop.

    The login page bounces back to the app while `currentUser` is still in
    localStorage (authManager.isAuthenticated reads exactly that). Redirecting
    without clearing it first means / -> /login -> / forever.
    """
    body = _function_body(_source(API_HELPER), "redirectToSignIn")
    for key in ("authToken", "refreshToken", "currentUser"):
        assert f"removeItem('{key}')" in body, f"{key} is left behind"
    cleared = body.index("removeItem('currentUser')")
    navigated = body.index("window.location.href =")
    assert cleared < navigated, "the session is cleared after the redirect, too late"


def test_the_login_page_does_not_redirect_to_itself():
    body = _function_body(_source(API_HELPER), "redirectToSignIn")
    assert "'/login'" in body or "indexOf('/login')" in body, (
        "nothing stops redirectToSignIn firing while already on /login"
    )


def test_a_failed_sign_in_does_not_bounce_off_the_sign_in_page():
    """A 401 from an auth endpoint is a wrong password, not a dead session."""
    body = _function_body(_source(API_HELPER), "isAuthEndpoint")
    for endpoint in ("/users/signin", "/users/signup", "/users/refresh"):
        assert endpoint in body, f"{endpoint} would redirect on a failed attempt"


def test_the_refresh_still_gets_its_single_retry():
    """The redirect must not have replaced the transparent token refresh."""
    body = _function_body(_source(API_HELPER), "authFetch")
    assert "refreshAccessToken()" in body
    assert re.search(r"authFetch\(url, options, true\)", body), (
        "the one retry after a successful refresh is gone"
    )
