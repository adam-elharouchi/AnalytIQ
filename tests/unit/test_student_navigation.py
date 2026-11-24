"""
tests/unit/test_student_navigation.py — every student tab reaches a student page.

This file exists because of G-1. `templates/student/_base.html` has linked
/student/sources from the bottom bar of every student screen since Phase 2,
no `sources.html` existed, and `register_frontend_routes` falls through to
`render_template("index.html")` for an unknown path. So a quarter of the
navigation on every screen of the mobile app quietly served the professor
platform's desktop home page, with a 200 and no error anywhere.

The general form of the bug is what this guards: a tab bar whose links are
written by hand, against templates that are discovered by path. Nothing
connects the two, so the test does.
"""

import re

import pytest


#: Pulled from the shared layout rather than hard-coded, so a tab added later
#: is covered without anyone remembering to update this list.
def _tabs_in_base():
    html = open("templates/student/_base.html", encoding="utf-8").read()
    nav = re.search(r"<nav[^>]*stu-tabs.*?</nav>", html, re.S)
    assert nav, "the student tab bar is gone from _base.html"
    # Any in-app href, not just /student/*: the Home tab points at "/" since
    # D-045 moved the student app to the root. Matching only /student/ would
    # have dropped Home from TABS silently, which is the kind of quiet
    # coverage loss this file exists to prevent.
    return re.findall(r'href="(/[^"]*)"', nav.group(0))


TABS = _tabs_in_base()


def test_the_tab_bar_was_actually_found():
    """A regex that matched nothing would make every test below vacuous."""
    assert len(TABS) >= 3, f"only found {TABS}"


@pytest.mark.parametrize("path", TABS)
def test_every_tab_serves_the_student_shell(client, path):
    """The failure this catches returns 200, so status alone proves nothing."""
    resp = client.get(path)
    assert resp.status_code == 200
    body = resp.get_data(as_text=True)
    assert "stu-shell" in body, (
        f"{path} returned 200 but not the student app — it fell through to "
        f"the generic frontend route"
    )


@pytest.mark.parametrize("path", TABS)
def test_no_tab_serves_the_professor_platform(client, path):
    body = client.get(path).get_data(as_text=True)
    assert "Data Analytics Learning Platform" not in body


def test_every_student_template_is_reachable_and_is_a_student_page(client):
    """The other direction: a template nobody can get to is dead weight."""
    import os

    for name in sorted(os.listdir("templates/student")):
        if not name.endswith(".html") or name.startswith("_"):
            continue
        path = "/student/" + name[:-5]
        # follow_redirects: /student/home is a permanent redirect to "/" since
        # D-045. Reachability is what this asserts, and a 301 to the real page
        # is reachable.
        resp = client.get(path, follow_redirects=True)
        assert resp.status_code == 200, f"{path} -> {resp.status_code}"
        assert "stu-shell" in resp.get_data(as_text=True), f"{path} is not the student shell"


def test_the_student_analytics_dashboard_is_linked_from_somewhere(client):
    """G-1 again: a page nothing links to is a page nobody finds.

    The Decks tab shipped broken for three phases because a hand-written
    link and a path-discovered template had nothing connecting them. This
    is the other half of that — a template that exists and is reachable by
    URL only.
    """
    import os

    assert os.path.exists("templates/admin-student-analytics.html")
    superadmin = open("templates/superadmin-dashboard.html", encoding="utf-8").read()
    assert "/admin-student-analytics" in superadmin, (
        "the student analytics dashboard is not linked from the superadmin "
        "dashboard, so nothing in the product leads to it"
    )
    assert client.get("/admin-student-analytics").status_code == 200
