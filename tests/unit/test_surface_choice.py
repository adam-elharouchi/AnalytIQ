"""
tests/unit/test_surface_choice.py — choosing between the two products (D-046).

D-045 gave each product its own address: the student app at "/" and the
professor platform at "/professor". That left one question open. A
student account has one product and nothing to choose, but every other
account has both, and role does not answer which they want — Adam is a
professor account who wants the app on his phone and the platform on his
laptop. So a dual-access account is asked once per device at /choose, and
the answer is remembered in localStorage.

There is no JavaScript test runner in this repository, so the behaviour
is checked the way test_pwa_shell.py checks the service worker: against
the source. Weaker than running it, and still enough to catch the
regressions that matter — a helper that stops being reachable from the
shell that calls it, a switch that navigates without recording, a page
that asks a student a question they have no answer to.
"""

import os
import re

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _read(*parts):
    with open(os.path.join(REPO_ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def constants_js():
    return _read("static", "js", "constants.js")


@pytest.fixture(scope="module")
def choose_js():
    return _read("static", "js", "choose.js")


@pytest.fixture(scope="module")
def auth_js():
    return _read("static", "js", "auth.js")


class TestThePageItself:
    def test_choose_is_reachable(self, client):
        resp = client.get("/choose")
        assert resp.status_code == 200

    def test_it_offers_exactly_two_ways_out(self, client):
        body = client.get("/choose").get_data(as_text=True)
        surfaces = re.findall(r'data-surface="([^"]+)"', body)
        assert sorted(surfaces) == ["app", "portal"], surfaces

    def test_it_has_no_inline_handler(self, client):
        """The enforced CSP has no 'unsafe-inline' (D-039 neighbourhood).

        An onclick here would be dropped by the browser and the cards
        would silently do nothing.

        Matches an actual attribute rather than the substring: the word
        appears in this page's own comment explaining why there isn't
        one, and in two JavaScript comments in base.html. The first
        version of this test failed on its own documentation.
        """
        body = client.get("/choose").get_data(as_text=True)
        handlers = re.findall(r"<[^>]*?\son[a-z]+\s*=", body)
        assert not handlers, f"inline event attributes on /choose: {handlers}"

    def test_it_loads_the_script_that_wires_it(self, client):
        body = client.get("/choose").get_data(as_text=True)
        assert "/static/js/choose.js" in body


class TestTheHelpersAreReachableFromBothShells:
    """The reason they live in constants.js rather than auth.js.

    The student app does not load auth.js, and 18 templates load auth.js
    without loading anything student-specific. constants.js is the one
    file both shells pull in, so it is the only place a helper can sit
    and be callable from both. If someone moves them for tidiness, the
    student settings switch throws ReferenceError and the sign-in
    redirect stops resolving — neither of which looks like a missing
    import at a glance.
    """

    @pytest.mark.parametrize(
        "template",
        ["templates/base.html", "templates/student/_base.html", "templates/signin-link.html"],
    )
    def test_every_shell_loads_constants_js(self, template):
        assert "constants.js" in _read(*template.split("/"))

    @pytest.mark.parametrize(
        "name",
        ["homeForSurface", "isStudentOnly", "rememberSurface", "storedSurface", "SURFACE_KEY"],
    )
    def test_the_helper_is_defined_in_constants(self, constants_js, name):
        assert name in constants_js, f"{name} is not in constants.js"

    def test_auth_js_does_not_redefine_them(self, auth_js):
        """Two definitions would drift, and the later load would win."""
        assert "function rememberSurface" not in auth_js
        assert "var SURFACE_KEY" not in auth_js


class TestWhereSignInSends:
    def test_a_student_is_never_asked(self, auth_js):
        """One product means no question. Asking implies an option they
        do not have, and the portal card would lead to a locked door."""
        assert re.search(r"isStudentOnly\(\)\)\s*return\s*'/'", auth_js), auth_js[-400:]

    def test_an_unset_preference_asks(self, auth_js):
        assert "'/choose'" in auth_js

    def test_a_stored_preference_is_used(self, auth_js):
        assert "homeForSurface(storedSurface())" in auth_js

    def test_an_unknown_surface_falls_through_to_asking(self, constants_js):
        """A corrupt or hand-edited key must not produce a blank page."""
        assert re.search(r"function homeForSurface[\s\S]{0,300}return null", constants_js)

    def test_both_sign_in_paths_share_one_rule(self):
        """Password sign-in and the magic link used to carry separate
        copies of the role check, which is how they could disagree."""
        signin_link = _read("static", "js", "signin-link.js")
        assert "homeForCurrentUser()" in signin_link
        assert "role === 'student'" not in signin_link


class TestYouCanAlwaysSwitchBack:
    def test_the_student_app_offers_the_portal(self):
        settings = _read("templates", "student", "settings.html")
        assert 'id="set-surface-card"' in settings
        assert "hidden" in settings, "the card must start hidden; a student must not see it"

    def test_the_portal_switch_is_hidden_from_students(self):
        js = _read("static", "js", "student-settings.js")
        assert "isStudentOnly()" in js, "the card is shown without checking the role"

    def test_switching_records_the_choice(self):
        """A switch that did not stick would have to be made every time."""
        js = _read("static", "js", "student-settings.js")
        assert "rememberSurface(SURFACE_PORTAL)" in js

    def test_the_platform_offers_the_app(self):
        nav = _read("static", "js", "navigation.js")
        assert "nav-study-link" in nav
        assert "rememberSurface(SURFACE_APP)" in nav

    def test_the_study_link_is_a_real_link(
        self,
    ):
        """href="/" rather than href="#", so middle-click and open-in-new-tab
        behave, and it still works if the handler never runs."""
        nav = _read("static", "js", "navigation.js")
        assert re.search(r'<li><a href="/" class="nav-study-link">', nav)


class TestTheChooserDoesNotStrandAnyone:
    def test_a_signed_out_visitor_is_sent_to_sign_in(self, choose_js):
        """Choosing a destination before having an account is a question
        about nothing, and both cards would bounce them anyway."""
        assert "'/login'" in choose_js

    def test_a_student_who_lands_here_is_sent_to_the_app(self, choose_js):
        assert "isStudentOnly()" in choose_js

    def test_the_choice_is_recorded_before_navigating(self, choose_js):
        """If the write throws, the navigation must still happen."""
        body = choose_js[choose_js.index("function go(") :]
        remember = body.index("rememberSurface(")
        navigate = body.index("window.location.href")
        assert remember < navigate, "it navigates before recording the choice"
