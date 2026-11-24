"""
tests/unit/test_pwa_shell.py — the installable app's contract (spec §5.3).

A service worker is the one thing here that can break the app for someone
and *keep* it broken: it sits in front of the network, outlives the page,
and a bad one serves its own stale copy after every deploy. These tests pin
the properties that make it safe rather than its implementation.

The one that matters most is that the API is never cached. A cached /api
response shows a student yesterday's due count as though it were today's,
or a deck that has been deleted — and unlike a stale stylesheet, nothing
about it looks wrong.
"""

import json
import os
import re

import pytest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SW_PATH = os.path.join(REPO_ROOT, "static", "sw.js")
MANIFEST_PATH = os.path.join(REPO_ROOT, "static", "manifest.json")


@pytest.fixture(scope="module")
def sw_source():
    with open(SW_PATH, encoding="utf-8") as fh:
        return fh.read()


@pytest.fixture(scope="module")
def manifest():
    with open(MANIFEST_PATH, encoding="utf-8") as fh:
        return json.load(fh)


class TestServiceWorkerSafety:
    def test_the_api_is_excluded_from_caching(self, sw_source):
        """The property the whole design hangs on."""
        assert "/api/" in sw_source, "the worker does not mention /api at all"
        # The exclusion must come before any caching happens, i.e. the
        # handler returns rather than falling through.
        api_guard = re.search(
            r"indexOf\('/api/'\)\s*===\s*0\s*\)\s*return", sw_source.replace("\n", " ")
        )
        assert api_guard, "there is no early return for /api/ requests"

    def test_no_api_path_is_in_the_precache_list(self, sw_source):
        """A precached API response would be stale from the moment it lands."""
        shell = re.search(r"var SHELL = \[(.*?)\];", sw_source, re.S)
        assert shell, "could not find the SHELL list"
        entries = re.findall(r"'([^']+)'", shell.group(1))
        assert entries, "the SHELL list is empty"
        # Path prefix, not substring: /static/js/api-helper.js is a script,
        # not an endpoint, and an earlier version of this test failed on it.
        offenders = [e for e in entries if e.startswith("/api/") or e == "/api"]
        assert not offenders, f"API paths in the precache list: {offenders}"

    def test_only_get_requests_are_handled(self, sw_source):
        """A cached POST would be a lost scan or a lost review."""
        assert "request.method !== 'GET'" in sw_source

    def test_cross_origin_requests_are_left_alone(self, sw_source):
        """Uploads go straight to Supabase; the worker must not touch them."""
        assert "url.origin !== self.location.origin" in sw_source

    def test_the_cache_name_is_versioned(self, sw_source):
        """Without a version, a deploy cannot evict the old shell."""
        assert re.search(r"var VERSION = '[^']+'", sw_source)
        assert "CACHE = 'analytiq-shell-' + VERSION" in sw_source

    def test_old_caches_are_deleted_on_activate(self, sw_source):
        assert "caches.delete" in sw_source
        assert "activate" in sw_source

    def test_a_deploy_takes_effect_without_closing_every_tab(self, sw_source):
        """An installed app is never closed, so waiting for that is 'never'."""
        assert "skipWaiting" in sw_source
        assert "clients.claim" in sw_source

    def test_there_is_a_kill_switch(self, sw_source):
        """The only way out of a wedged worker that does not need the
        student to clear site data by hand."""
        assert "unregister" in sw_source
        assert "selfDestruct" in sw_source

    def test_precaching_tolerates_a_missing_file(self, sw_source):
        """cache.addAll is all-or-nothing: one 404 and nobody gets a worker."""
        # Checked as a call, not as a substring: the comment above the
        # loop explains why addAll is avoided and mentions it by name.
        assert not re.search(
            r"\bcache(s)?\.addAll\s*\(", sw_source
        ), "addAll is being called; one 404 would fail the whole install"
        assert "cache.add(url).catch" in sw_source


class TestServiceWorkerIsServedCorrectly:
    def test_it_is_served_from_the_root_so_its_scope_covers_the_app(self, client):
        """At /static/sw.js it could only control /static/ — never a
        navigation to /student/home, which is the entire point."""
        resp = client.get("/sw.js")
        assert resp.status_code == 200
        assert "javascript" in resp.headers["Content-Type"]

    def test_the_worker_itself_is_never_cached(self, client):
        """A cached service worker cannot be replaced, which turns one bad
        deploy into a permanent one."""
        resp = client.get("/sw.js")
        cache_control = resp.headers.get("Cache-Control", "")
        assert "no-store" in cache_control or "no-cache" in cache_control

    def test_the_scope_header_is_present(self, client):
        assert client.get("/sw.js").headers.get("Service-Worker-Allowed") == "/"


class TestManifest:
    def test_it_opens_the_student_app_not_the_professor_platform(self, manifest):
        """The whole reason the landing question mattered."""
        assert manifest["start_url"] == "/"

    def test_the_manifest_id_did_not_move_with_the_start_url(self, manifest):
        """Changing `id` would install a second app beside the first.

        `id` is how a browser decides whether it already has this app. D-045
        moved start_url from /student/home to /, and it is tempting to move
        `id` with it — but anyone who installed the app before that would
        then be offered a duplicate rather than an update.
        """
        assert manifest["id"] == "/student/home"

    def test_it_is_standalone(self, manifest):
        assert manifest["display"] == "standalone"

    @pytest.mark.parametrize("size", ["192x192", "512x512"])
    def test_both_required_sizes_exist_in_both_purposes(self, manifest, size):
        for purpose in ("any", "maskable"):
            matching = [
                i
                for i in manifest["icons"]
                if i["sizes"] == size and purpose in i.get("purpose", "any")
            ]
            assert matching, f"no {size} icon with purpose {purpose}"

    def test_every_icon_file_exists_and_is_a_png(self, manifest):
        """A manifest pointing at a missing icon fails the install prompt
        with nothing in the console that says why."""
        for icon in manifest["icons"]:
            path = os.path.join(REPO_ROOT, icon["src"].lstrip("/"))
            assert os.path.exists(path), f"missing icon {icon['src']}"
            with open(path, "rb") as fh:
                assert fh.read(8) == b"\x89PNG\r\n\x1a\n", f"{icon['src']} is not a PNG"

    def test_the_manifest_is_served(self, client):
        resp = client.get("/static/manifest.json")
        assert resp.status_code == 200

    def test_the_student_pages_link_it(self, client):
        body = client.get("/student/scan").get_data(as_text=True)
        assert 'rel="manifest"' in body
        assert "apple-touch-icon" in body

    @pytest.mark.parametrize("path", ["/", "/login"])
    def test_the_public_entry_pages_link_it(self, client, path):
        """Reported from a real iPhone on 2026-11-24.

        Adam added myanalytiq.com to his home screen and got a bookmark
        back to the marketing page instead of the app. iOS reads the
        manifest from the page you are standing on when you tap Add to
        Home Screen, and until this fix only /student/* carried the link —
        so the two pages a person is most likely to be on when they decide
        to install, the landing page and sign-in, offered iOS nothing.

        No manifest means no start_url and no display:standalone: Safari
        falls back to a screenshot icon, the page title, and a tab with
        browser chrome. The app looked like it did not install.
        """
        body = client.get(path).get_data(as_text=True)
        assert 'rel="manifest"' in body, f"{path} offers iOS no manifest to install from"
        assert "apple-touch-icon" in body, f"{path} has no home-screen icon"
        assert "apple-mobile-web-app-title" in body, f"{path} has no home-screen name"

    def test_the_professor_platform_does_not_link_it(self, client):
        """The exclusion is deliberate, not an oversight.

        start_url is /student/home. Putting the manifest in base.html would
        be the obvious way to "finish the job" above, and it would mean a
        professor who installs /home gets an icon that opens the student
        app. Hence extra_head on /login rather than the shared base.
        """
        body = client.get("/home").get_data(as_text=True)
        assert 'rel="manifest"' not in body, (
            "the professor platform links the manifest, so installing /home "
            "would open the student app"
        )

    def test_shortcuts_point_at_real_pages(self, manifest, client):
        for shortcut in manifest.get("shortcuts", []):
            assert client.get(shortcut["url"]).status_code == 200, shortcut["url"]


class TestInstallOnIOS:
    """The install card was invisible on every iPhone until 2026-11-24.

    `beforeinstallprompt` is a Chromium API. Safari has never implemented it
    and does not intend to — on iOS the install is Share → Add to Home
    Screen, done by hand. Treating "no prompt fired" as "cannot install"
    meant the card never appeared on the platform that is most of the
    audience for a student phone app.

    There is no JavaScript test runner in this repository, so this checks
    the source the way test_escape_html_attribute_safety.py does. Weaker
    than running it, and still enough to catch the regression where someone
    collapses the two paths back into one.
    """

    def test_ios_is_detected_separately_from_the_install_prompt(self, sw_source):
        with open(os.path.join(REPO_ROOT, "static/js/student-pwa.js"), encoding="utf-8") as fh:
            pwa = fh.read()
        assert (
            "analytiqShouldExplainInstall" in pwa
        ), "nothing distinguishes 'no prompt available' from 'cannot install'"
        assert "iphone|ipad|ipod" in pwa.lower()
        # iPadOS 13+ reports a desktop Safari UA; touch points give it away.
        assert "maxTouchPoints" in pwa

    def test_an_already_installed_app_is_not_told_to_install(self):
        with open(os.path.join(REPO_ROOT, "static/js/student-pwa.js"), encoding="utf-8") as fh:
            pwa = fh.read()
        assert "standalone" in pwa

    def test_the_settings_screen_carries_the_ios_instructions(self):
        with open(
            os.path.join(REPO_ROOT, "templates/student/settings.html"), encoding="utf-8"
        ) as fh:
            settings = fh.read()
        assert "set-install-ios" in settings
        assert "Add to Home Screen" in settings

    def test_the_settings_script_shows_one_path_or_the_other(self):
        with open(os.path.join(REPO_ROOT, "static/js/student-settings.js"), encoding="utf-8") as fh:
            js = fh.read()
        assert "analytiqShouldExplainInstall" in js
        assert "installIos" in js


class TestHealthReportsTheRealPool:
    def test_the_pool_figures_come_from_config_not_a_literal(self, client):
        """They said 25/2 while the real pool was 5/1 until 2026-11-24.

        That is the one number you would look at while debugging "connection
        pool exhausted", and it was five times too reassuring.
        """
        import config

        body = client.get(
            "/api/health/detail",
            headers={"X-Test-User-ID": "u1", "X-Test-User-Role": "superadmin"},
        ).get_json()
        pool = body["services"]["database"]["connection_pool"]
        assert pool["max_connections"] == config.DB_POOL_MAX_CONNECTIONS
        assert pool["min_connections"] == config.DB_POOL_MIN_CONNECTIONS
