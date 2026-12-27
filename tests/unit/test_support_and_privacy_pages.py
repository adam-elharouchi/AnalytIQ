"""
tests/unit/test_support_and_privacy_pages.py — the two pages the stores check (D-071).

Apple and Google open the Support and Privacy URLs before approving an app.
Before D-071 /support had no page, and nothing noticed: the catch-all route
answers any unknown path with the student app's home screen and a 200. So the
tests here look for the page's own content; a status code proves nothing.
"""

import re
from pathlib import Path

import pytest

import config

ROOT = Path(__file__).resolve().parents[2]


def _html(client, path):
    resp = client.get(path)
    assert resp.status_code == 200
    return resp.get_data(as_text=True)


class TestSupportPage:
    def test_it_is_a_support_page_and_not_the_home_screen(self, client):
        html = _html(client, "/support")
        assert 'id="supportForm"' in html
        assert "<title>Support" in html

    def test_everything_the_script_looks_up_is_there(self, client):
        html = _html(client, "/support")
        script = (ROOT / "static/js/support.js").read_text(encoding="utf-8")
        ids = set(re.findall(r"getElementById\('([^']+)'\)", script))
        assert len(ids) >= 7
        missing = {i for i in ids if f'id="{i}"' not in html}
        assert not missing

    def test_it_does_not_send_a_signed_out_visitor_to_login(self, client):
        """contact.js redirects to /login. Someone who can't sign in needs this page."""
        html = _html(client, "/support")
        assert "contact.js" not in html
        assert "auth.js" not in html

    def test_the_form_never_asks_for_more_than_the_server_accepts(self, client):
        html = _html(client, "/support")
        limits = {
            "supportName": config.MAX_NAME_LENGTH,
            "supportEmail": config.MAX_EMAIL_LENGTH,
            "supportMessage": config.MAX_GENERIC_TEXT_LENGTH,
        }
        for field, server_limit in limits.items():
            tag = re.search(rf'<(?:input|textarea)[^>]*id="{field}"[^>]*>', html).group(0)
            assert int(re.search(r'maxlength="(\d+)"', tag).group(1)) <= server_limit

    def test_the_account_deletion_link_for_google_play_has_a_target(self, client):
        """docs/APP_STORE.md gives Google /support#delete-account."""
        assert '<details class="stu-card sup-faq" id="delete-account">' in _html(client, "/support")


class TestSomebodyCanReadTheMessages:
    def test_the_inbox_has_a_tab_that_opens_it(self, client):
        """It sat in a section no tab pointed at, so every message was unseen."""
        html = _html(client, "/superadmin-dashboard")
        before_inbox = html[: html.index('id="support-table-body"')]
        section = re.findall(r'<section id="([^"]+)"', before_inbox)[-1]
        assert f'data-target="{section}"' in html


class TestPrivacyPolicy:
    def test_it_covers_the_app(self, client):
        html = _html(client, "/privacy")
        assert 'id="app"' in html
        for fact in ("Gemini", "Supabase", "Render", "Delete account", "PDF", "time zone"):
            assert fact in html[html.index('id="app"') : html.index("1. Information We Collect")]

    def test_it_says_how_to_make_contact(self, client):
        html = _html(client, "/privacy")
        contact = html[html.index("14. Contact") :]
        assert 'href="/support"' in contact

    def test_it_does_not_yet_promise_what_google_does_with_pages(self, client):
        """Only true on a paid Gemini project, which Adam has to confirm (D-071)."""
        text = " ".join(_html(client, "/privacy").split())
        assert "does not use it to train" not in text

    def test_links_between_the_two_pages_land_somewhere(self, client):
        support, privacy = _html(client, "/support"), _html(client, "/privacy")
        for source, path, target in (
            (support, "/privacy", privacy),
            (privacy, "/support", support),
        ):
            anchors = re.findall(rf'href="{path}#([^"]+)"', source)
            assert anchors
            for anchor in anchors:
                assert f'id="{anchor}"' in target


class TestContactAddress:
    @pytest.mark.parametrize("path", ["/support", "/privacy"])
    def test_none_is_shown_until_one_is_set(self, client, monkeypatch, path):
        monkeypatch.setattr(config, "SUPPORT_EMAIL", "")
        assert "mailto:" not in _html(client, path)

    @pytest.mark.parametrize("path", ["/support", "/privacy"])
    def test_it_is_shown_once_set(self, client, monkeypatch, path):
        monkeypatch.setattr(config, "SUPPORT_EMAIL", "help@example.com")
        assert '<a href="mailto:help@example.com">help@example.com</a>' in _html(client, path)

    @pytest.mark.parametrize("path", ["/support", "/privacy"])
    def test_neither_page_names_the_expiring_domain(self, client, path):
        assert "myanalytiq.org" not in _html(client, path)
