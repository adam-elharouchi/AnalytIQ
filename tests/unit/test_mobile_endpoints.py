"""
tests/unit/test_mobile_endpoints.py — what a native app needs that a browser
does not (N1: D-051, D-053).

  the version gate   a build older than APP_MIN_VERSION gets 426 and where
                     to update; nothing else is ever refused by it
  app config         reachable by a build too old for everything else
  link files         /.well-known answers JSON or a real 404 — never the
                     student app's HTML, which is what the catch-all serves
"""

import pytest

import config
from blueprints.mobile import parse_version

V = "X-AnalytIQ-App-Version"
AUTH = {"X-Test-User-ID": "u1", "X-Test-User-Role": "student"}


@pytest.fixture
def minimum(monkeypatch):
    monkeypatch.setattr(config, "APP_MIN_VERSION", "1.2.0")
    monkeypatch.setattr(config, "APP_STORE_URL_IOS", "https://apps.apple.com/app/id1")


class TestParseVersion:
    @pytest.mark.parametrize(
        "raw, parsed",
        [("1.2.3", (1, 2, 3)), ("1.2", (1, 2, 0)), ("2", (2, 0, 0)), (" 1.10.0 ", (1, 10, 0))],
    )
    def test_plain_versions(self, raw, parsed):
        assert parse_version(raw) == parsed

    @pytest.mark.parametrize("raw", ["", None, "1.2.3-beta", "v1.2", "1.2.3.4", "abc"])
    def test_anything_else_is_none(self, raw):
        assert parse_version(raw) is None

    def test_numeric_not_string_order(self):
        """'1.10' is newer than '1.9'; a string comparison says otherwise."""
        assert parse_version("1.10.0") > parse_version("1.9.0")


class TestVersionGate:
    def test_an_old_build_is_told_to_update(self, client, mock_db, minimum):
        resp = client.get(
            "/api/v1/student/home",
            headers={**AUTH, V: "1.1.9", "X-AnalytIQ-Platform": "ios"},
        )
        assert resp.status_code == 426
        body = resp.get_json()
        assert body["code"] == "update_required"
        assert body["min_version"] == "1.2.0"
        assert body["store_url"] == "https://apps.apple.com/app/id1"

    def test_the_gate_runs_before_auth(self, client, mock_db, minimum):
        """An old build with an expired token must hear 'update', not 'sign
        in again' — signing in again would not help it."""
        resp = client.get("/api/v1/student/home", headers={V: "1.0.0"})
        assert resp.status_code == 426

    def test_a_current_build_passes(self, client, mock_db, minimum):
        resp = client.get("/api/v1/student/profile", headers={**AUTH, V: "1.2.0"})
        assert resp.status_code != 426

    def test_a_browser_never_meets_the_gate(self, client, mock_db, minimum):
        """Browsers send no version header: the web app and the professor
        platform cannot be affected by this."""
        resp = client.get("/api/v1/student/profile", headers=AUTH)
        assert resp.status_code != 426

    def test_a_malformed_version_is_let_through(self, client, mock_db, minimum):
        """Refusing it would lock a build out over its own header typo, and
        no server change could undo that for builds already installed."""
        resp = client.get("/api/v1/student/profile", headers={**AUTH, V: "1.2.0-beta"})
        assert resp.status_code != 426

    def test_no_minimum_means_no_gate(self, client, mock_db, monkeypatch):
        monkeypatch.setattr(config, "APP_MIN_VERSION", "")
        resp = client.get("/api/v1/student/profile", headers={**AUTH, V: "0.0.1"})
        assert resp.status_code != 426

    def test_an_old_build_can_still_ask_why(self, client, minimum):
        resp = client.get("/api/v1/app/config", headers={V: "0.0.1"})
        assert resp.status_code == 200
        assert resp.get_json()["min_version"] == "1.2.0"

    def test_health_stays_reachable(self, client, minimum):
        assert client.get("/api/health", headers={V: "0.0.1"}).status_code != 426


class TestAppConfig:
    def test_is_public_and_says_what_it_supports(self, client, minimum):
        resp = client.get("/api/v1/app/config")
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["api_version"] == "v1"
        assert body["store_urls"]["ios"] == "https://apps.apple.com/app/id1"
        assert body["store_urls"]["android"] is None

    def test_unset_minimum_is_null_not_empty_string(self, client, monkeypatch):
        monkeypatch.setattr(config, "APP_MIN_VERSION", "")
        assert client.get("/api/v1/app/config").get_json()["min_version"] is None


AASA = "/.well-known/apple-app-site-association"
ASSETLINKS = "/.well-known/assetlinks.json"


class TestLinkFiles:
    @pytest.mark.parametrize("path", [AASA, ASSETLINKS])
    def test_unconfigured_is_a_json_404_not_the_app(self, client, monkeypatch, path):
        """Without these routes the catch-all answered with the student app's
        HTML and a 200 — an HTML page where iOS expects the association."""
        for name in ("APPLE_TEAM_ID", "IOS_BUNDLE_ID", "ANDROID_PACKAGE_NAME"):
            monkeypatch.setattr(config, name, "")
        monkeypatch.setattr(config, "ANDROID_SHA256_CERT_FINGERPRINTS", [])
        resp = client.get(path)
        assert resp.status_code == 404
        assert resp.is_json

    def test_apple_association_names_the_app_and_the_email_links(self, client, monkeypatch):
        monkeypatch.setattr(config, "APPLE_TEAM_ID", "ABCDE12345")
        monkeypatch.setattr(config, "IOS_BUNDLE_ID", "com.myanalytiq.app")
        resp = client.get(AASA)
        assert resp.status_code == 200
        assert resp.mimetype == "application/json"
        details = resp.get_json()["applinks"]["details"][0]
        assert details["appIDs"] == ["ABCDE12345.com.myanalytiq.app"]
        paths = [c["/"] for c in details["components"]]
        # The two links the server emails.
        assert "/signin-link*" in paths
        assert "/reset-password.html*" in paths

    def test_the_paths_match_the_links_the_server_actually_sends(self):
        """If the magic-link or reset URL moves, the association must move
        with it, or the email silently goes back to opening Safari."""
        import inspect

        import blueprints.auth as auth

        source = inspect.getsource(auth)
        assert "/signin-link?token=" in source
        assert "reset-password.html?token=" in source

    def test_android_links_name_the_package_and_its_signing_key(self, client, monkeypatch):
        monkeypatch.setattr(config, "ANDROID_PACKAGE_NAME", "com.myanalytiq.app")
        monkeypatch.setattr(config, "ANDROID_SHA256_CERT_FINGERPRINTS", ["AA:BB"])
        resp = client.get(ASSETLINKS)
        assert resp.status_code == 200
        target = resp.get_json()[0]["target"]
        assert target == {
            "namespace": "android_app",
            "package_name": "com.myanalytiq.app",
            "sha256_cert_fingerprints": ["AA:BB"],
        }
