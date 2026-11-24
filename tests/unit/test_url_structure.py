"""
tests/unit/test_url_structure.py — which product each URL serves (D-045).

Adam set this structure after installing the app on his phone and finding
the URLs confusing: the root was a marketing page for the professor
platform, `/home` was the professor platform, and the student app — the
actual product — was three path segments deep at `/student/home`.

    /            the student app
    /home        301 -> /professor   (where the platform used to live)
    /professor   the professor platform
    /student/*   the student app's other screens

Two properties are worth a test rather than a comment.

**The redirects have to hold.** `/home` is in every professor's bookmarks
and `/student/home` is the `start_url` of every phone that installed the
app before this change. Neither may 404, and neither may quietly start
serving the other product.

**The two products must not be reachable at each other's addresses.**
The bug this guards is the one from G-1: `register_frontend_routes` falls
through to a template for any unknown path, so a route that silently stops
resolving does not 404 — it serves the other product with a 200. Status
codes prove nothing here; these assertions look at the body.
"""

import pytest

#: A marker that appears on the student shell and nowhere else.
STUDENT_MARKER = "stu-shell"

#: Likewise for the professor platform's home page.
PROFESSOR_MARKER = "Data Analytics Learning Platform"


def _body(client, path, **kw):
    return client.get(path, **kw).get_data(as_text=True)


class TestTheRootIsTheStudentApp:
    def test_the_root_serves_the_student_app(self, client):
        resp = client.get("/")
        assert resp.status_code == 200
        assert STUDENT_MARKER in resp.get_data(as_text=True)

    def test_the_root_is_not_the_professor_platform(self, client):
        """It was, by way of a marketing page for it, until D-045."""
        assert PROFESSOR_MARKER not in _body(client, "/")

    def test_the_deleted_marketing_page_is_gone(self, client):
        """landing.html was deleted, not just unrouted.

        If someone restores the template, the catch-all would serve it at
        /landing and the confusion comes back.
        """
        assert "Executable Syllabus" not in _body(client, "/")
        assert "Executable Syllabus" not in _body(client, "/landing")


class TestTheProfessorPlatformKeptItsDoor:
    def test_professor_serves_the_platform(self, client):
        resp = client.get("/professor")
        assert resp.status_code == 200
        assert PROFESSOR_MARKER in resp.get_data(as_text=True)

    def test_it_is_a_declared_route_not_a_fallthrough(self, app):
        """It resolved before D-045 too, but only by accident.

        With no `templates/professor.html`, the catch-all reached its final
        `render_template("index.html")`. That fallback now serves the
        student app, so without a declared rule /professor would quietly
        become the student app — the professor platform would have no
        address at all.
        """
        rules = {r.rule for r in app.url_map.iter_rules()}
        assert "/professor" in rules, (
            "/professor is not a declared route; it is resolving through the "
            "catch-all, which no longer serves the professor platform"
        )


class TestTheOldAddressesStillWork:
    @pytest.mark.parametrize(
        "old,new",
        [
            ("/home", "/professor"),
            ("/student/home", "/"),
        ],
    )
    def test_it_is_a_permanent_redirect(self, client, old, new):
        resp = client.get(old)
        assert resp.status_code == 301, f"{old} returned {resp.status_code}, not a 301"
        assert resp.headers["Location"].endswith(new)

    def test_home_lands_on_the_professor_platform(self, client):
        """A professor's bookmark has to still reach their product."""
        assert PROFESSOR_MARKER in _body(client, "/home", follow_redirects=True)

    def test_student_home_lands_on_the_student_app(self, client):
        """This is the start_url of every phone that installed the app
        before D-045 moved it to the root."""
        assert STUDENT_MARKER in _body(client, "/student/home", follow_redirects=True)


class TestAnUnknownPathStaysInTheStudentApp:
    def test_a_typo_does_not_serve_the_professor_platform(self, client):
        """The catch-all's last resort used to be index.html.

        Leaving it there would mean that after D-045 a mistyped URL took a
        student out of the app they are using and into the other product.
        """
        body = _body(client, "/this-path-does-not-exist")
        assert PROFESSOR_MARKER not in body
        assert STUDENT_MARKER in body
