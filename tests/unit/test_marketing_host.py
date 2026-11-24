"""
tests/unit/test_marketing_host.py — two domains, one deployment.

myanalytiq.org is the institutional page; myanalytiq.com is the product. The
behaviour that matters is the redirect: authentication is a JWT in
localStorage, which is per-origin, so a student who ends up signed in on .org
is silently signed out the moment a link moves them to .com. Keeping exactly
one origin for the app removes that failure mode.

These tests therefore care as much about what is *not* served on .org as what
is.
"""

import pytest

import config


@pytest.fixture
def marketing_client(monkeypatch):
    """An app with the marketing host active, built fresh so the hook binds."""
    monkeypatch.setenv("FLASK_ENV", "testing")
    monkeypatch.setattr(config, "MARKETING_HOST", "myanalytiq.org")
    monkeypatch.setattr(config, "APP_HOST", "myanalytiq.com")

    from app import create_app

    app = create_app()
    app.config["TESTING"] = True
    app.config["WTF_CSRF_ENABLED"] = False
    return app.test_client()


class TestTheInstitutionalPage:
    def test_the_root_of_org_serves_the_marketing_page(self, marketing_client):
        resp = marketing_client.get("/", headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 200
        assert b"Study from your own material" in resp.data

    def test_www_is_treated_the_same(self, marketing_client):
        resp = marketing_client.get("/", headers={"Host": "www.myanalytiq.org"})
        assert resp.status_code == 200
        assert b"Study from your own material" in resp.data

    def test_the_host_match_ignores_a_port(self, marketing_client):
        resp = marketing_client.get("/", headers={"Host": "myanalytiq.org:8080"})
        assert resp.status_code == 200

    def test_the_match_is_case_insensitive(self, marketing_client):
        resp = marketing_client.get("/", headers={"Host": "MyAnalytIQ.ORG"})
        assert resp.status_code == 200

    def test_its_own_stylesheet_is_served_not_redirected(self, marketing_client):
        """Otherwise the page renders unstyled while the redirect bounces it."""
        resp = marketing_client.get("/static/css/marketing.css", headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 200


class TestEverythingElseGoesToTheApp:
    @pytest.mark.parametrize(
        "path",
        ["/home", "/student/scan", "/student/home", "/login", "/portfolio", "/api/health"],
    )
    def test_app_paths_redirect_to_the_product_domain(self, marketing_client, path):
        resp = marketing_client.get(path, headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 301
        assert resp.headers["Location"] == f"https://myanalytiq.com{path}"

    def test_the_query_string_survives_the_redirect(self, marketing_client):
        """A deck link with ?source=... must still land on the right deck."""
        resp = marketing_client.get(
            "/student/deck?source=abc123", headers={"Host": "myanalytiq.org"}
        )
        assert resp.status_code == 301
        assert resp.headers["Location"] == "https://myanalytiq.com/student/deck?source=abc123"

    def test_the_redirect_is_permanent(self, marketing_client):
        """301 so browsers and search engines stop asking."""
        resp = marketing_client.get("/home", headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 301

    def test_a_post_is_redirected_without_losing_its_body(self, marketing_client):
        """308, not 301: a browser downgrades a 301'd POST to a GET and drops
        the payload, so a misaimed form would fail unexplainably."""
        resp = marketing_client.post("/api/users/signin", headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 308
        assert resp.headers["Location"] == "https://myanalytiq.com/api/users/signin"

    def test_a_get_is_a_plain_permanent_redirect(self, marketing_client):
        resp = marketing_client.get("/home", headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 301


class TestTheProductDomainIsUntouched:
    def test_the_app_host_still_serves_the_app(self, marketing_client):
        resp = marketing_client.get("/", headers={"Host": "myanalytiq.com"})
        assert resp.status_code == 200
        assert b"Study from your own material" not in resp.data

    def test_an_unrelated_host_is_untouched(self, marketing_client):
        """Render's own *.onrender.com hostname, and local development."""
        resp = marketing_client.get("/", headers={"Host": "analytiq.onrender.com"})
        assert resp.status_code == 200
        assert b"Study from your own material" not in resp.data

    def test_health_still_answers_on_the_app_host(self, marketing_client):
        """Render's health check must not be redirected into a 301."""
        resp = marketing_client.get("/api/health", headers={"Host": "myanalytiq.com"})
        assert resp.status_code in (200, 503)


class TestItCanBeTurnedOff:
    def test_an_empty_marketing_host_leaves_both_domains_serving_the_app(self, monkeypatch):
        monkeypatch.setenv("FLASK_ENV", "testing")
        monkeypatch.setattr(config, "MARKETING_HOST", "")

        from app import create_app

        app = create_app()
        app.config["TESTING"] = True
        resp = app.test_client().get("/", headers={"Host": "myanalytiq.org"})
        assert resp.status_code == 200
        assert b"Study from your own material" not in resp.data
