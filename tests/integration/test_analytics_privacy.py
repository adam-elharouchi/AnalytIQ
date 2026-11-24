"""
Integration tests — the analytics layer cannot leak a student (Phase 6).

This is the file that makes the Phase 6 design acceptable. The analytics
module deliberately reads as the table owner, bypassing the Row Level
Security that protects every other student query, because a platform total
scoped to one student is not a total. The trade is that one module can see
everyone's rows, and the only thing standing between that and a leak is
that it never selects anything row-shaped.

"Never selects anything row-shaped" is an assertion about code that will be
edited by people who have not read the docstring. So it is tested as a
property instead: seed a student whose every text field is a unique marker,
call every endpoint, and fail if any marker comes back.

The authorisation tests matter less but are cheaper: a student or professor
reaching these numbers would be a different and more obvious bug.
"""

import json
import uuid

import pytest

from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture

#: Every text field the seeded student owns carries this. If it appears in
#: any analytics response, something selected a column it should not have.
MARKER = "CANARY" + uuid.uuid4().hex[:10].upper()


@pytest.fixture
def student_with_markers(own_conn):  # noqa: F811
    """A student whose notes, answers and problems are all traceable."""
    uid = make_user_id()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
            (uid, f"{MARKER} Student", f"{MARKER.lower()}@example.edu"),
        )
        cur.execute(
            "INSERT INTO student_sources (id, user_id, title, status) VALUES (%s, %s, %s, 'ready')",
            (f"{uid}_src", uid, f"{MARKER} lecture title"),
        )
        cur.execute(
            "INSERT INTO student_source_pages (id, user_id, source_id, page_no, extracted_text) "
            "VALUES (%s, %s, %s, 1, %s)",
            (f"{uid}_pg", uid, f"{uid}_src", f"{MARKER} the private notes"),
        )
        cur.execute(
            "INSERT INTO student_cards (id, user_id, source_id, type, front, back, source_quote) "
            "VALUES (%s, %s, %s, 'basic', %s, %s, %s)",
            (f"{uid}_card", uid, f"{uid}_src", f"{MARKER} front", f"{MARKER} back",
             f"{MARKER} quote"),
        )
        cur.execute(
            "INSERT INTO student_exercises (id, user_id, source_id, type, prompt, source_quote) "
            "VALUES (%s, %s, %s, 'short', %s, %s)",
            (f"{uid}_ex", uid, f"{uid}_src", f"{MARKER} prompt", f"{MARKER} quote"),
        )
        cur.execute(
            "INSERT INTO student_attempts (id, user_id, exercise_id, answer, score, graded_by, "
            " feedback, criteria) VALUES (%s, %s, %s, %s, 0.5, 'ai', %s, %s)",
            (
                f"{uid}_att", uid, f"{uid}_ex", f"{MARKER} my answer", f"{MARKER} feedback",
                json.dumps([{"point": f"{MARKER} point", "met": False,
                             "evidence": f"{MARKER} evidence",
                             "claimed_without_evidence": True}]),
            ),
        )
        cur.execute(
            "INSERT INTO student_solutions (id, user_id, source_id, problem_latex, "
            " computed_answer, ai_answer, verified, steps_total, steps_verified) "
            "VALUES (%s, %s, %s, %s, %s, %s, true, 1, 1)",
            (f"{uid}_sol", uid, f"{uid}_src", f"{MARKER} problem", f"{MARKER} computed",
             f"{MARKER} claimed"),
        )
        cur.execute(
            "INSERT INTO student_card_reviews (id, user_id, card_id, rating) VALUES (%s, %s, %s, 3)",
            (f"{uid}_rev", uid, f"{uid}_card"),
        )
        cur.execute(
            "INSERT INTO student_usage_daily (user_id, date, pages_scanned) "
            "VALUES (%s, CURRENT_DATE, 3)",
            (uid,),
        )
        cur.execute(
            "INSERT INTO student_jobs (id, user_id, source_id, type, status, tokens_in, tokens_out,"
            " error) VALUES (%s, %s, %s, 'extract', 'done', 100, 50, %s)",
            (f"{uid}_job", uid, f"{uid}_src", f"{MARKER} error text"),
        )
        cur.execute(
            "INSERT INTO student_ai_logs (id, user_id, job_id, provider, model, latency_ms, "
            " response, error) VALUES (%s, %s, %s, 'gemini', 'flash', 10, %s, %s)",
            (f"{uid}_log", uid, f"{uid}_job", f"{MARKER} raw response", f"{MARKER} log error"),
        )
    own_conn.commit()
    yield uid
    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


def _walk(value):
    """Every scalar inside a nested response."""
    if isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _walk(v)
    elif isinstance(value, list):
        for item in value:
            yield from _walk(item)
    else:
        yield value


ENDPOINTS = [
    "/api/v1/admin/student-analytics/overview",
    "/api/v1/admin/student-analytics/cost",
    "/api/v1/admin/student-analytics/quality",
]

ADMIN = {"X-Test-User-ID": "admin-1", "X-Test-User-Role": "superadmin"}


class TestNothingLeaks:
    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_no_student_text_appears_in_any_response(
        self, client, student_with_markers, path
    ):
        """The property the whole Phase 6 design rests on."""
        resp = client.get(path, headers=ADMIN)
        assert resp.status_code == 200
        body = resp.get_data(as_text=True)
        assert MARKER not in body, (
            f"{path} returned seeded student content — something in "
            f"services/student/analytics.py is selecting a text column"
        )

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_no_user_id_appears_in_any_response(
        self, client, student_with_markers, path
    ):
        """An id is not text, but it is still a person."""
        body = client.get(path, headers=ADMIN).get_data(as_text=True)
        assert student_with_markers not in body

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_every_value_returned_is_a_number_or_a_known_label(
        self, client, student_with_markers, path
    ):
        """Stronger than searching for the marker: a free-text value from
        *any* source has no business in an aggregate, so the shape of the
        response is checked rather than its content.

        The only strings allowed out are keys, model names and the window
        label — all of them configuration, none of them student data.
        """
        import config

        allowed_strings = {
            config.GEMINI_STUDENT_MODEL,
            config.GEMINI_STUDENT_FALLBACK_MODEL,
            "some-fallback-model",
            "flash",
            None,
        }
        body = client.get(path, headers=ADMIN).get_json()
        for value in _walk(body):
            if isinstance(value, str) and value not in allowed_strings:
                # Keys are yielded too; they are snake_case identifiers.
                assert value.replace("_", "").isalnum() and value.islower(), (
                    f"{path} returned an unexpected string: {value!r}"
                )


class TestAuthorisation:
    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_a_student_is_refused(self, client, path):
        resp = client.get(
            path, headers={"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_a_professor_is_refused(self, client, path):
        resp = client.get(
            path, headers={"X-Test-User-ID": "prof-1", "X-Test-User-Role": "professor"}
        )
        assert resp.status_code == 403

    @pytest.mark.parametrize("path", ENDPOINTS)
    def test_anonymous_is_refused(self, client, path):
        assert client.get(path).status_code in (401, 403)


class TestWindowClamping:
    def test_an_absurd_window_is_clamped(self, client, student_with_markers):
        body = client.get(
            "/api/v1/admin/student-analytics/cost?days=999999", headers=ADMIN
        ).get_json()
        assert body["days"] <= 365

    def test_a_nonsense_window_falls_back_to_the_default(
        self, client, student_with_markers
    ):
        body = client.get(
            "/api/v1/admin/student-analytics/cost?days=banana", headers=ADMIN
        ).get_json()
        assert body["days"] == 30


class TestMigrationHealth:
    """Gap audit G-6: nothing reported migration drift until Phase 6.

    The boot-time runner catches every exception and logs a warning, so a
    schema that never applied looked exactly like one that did — the app
    started and the feature failed later with a column error.
    """

    def test_it_reports_every_migration_applied(self, client):
        body = client.get("/api/health/detail", headers=ADMIN).get_json()
        migrations = body["services"]["migrations"]
        assert migrations["status"] == "healthy"
        assert migrations["pending"] == []
        assert migrations["applied"] == migrations["total"] > 0

    def test_it_notices_a_migration_that_never_applied(self, client, own_conn):  # noqa: F811
        """Simulated by forgetting one, which is what a restored backup or a
        hand-edited schema looks like."""
        import blueprints.health as health_module

        forgotten = "023_magic_link_tokens.sql"
        with own_conn.cursor() as cur:
            cur.execute("DELETE FROM schema_migrations WHERE filename = %s", (forgotten,))
        own_conn.commit()
        health_module._health_cache = None  # the check is cached for 30s

        try:
            body = client.get("/api/health/detail", headers=ADMIN).get_json()
            migrations = body["services"]["migrations"]
            assert migrations["status"] == "pending"
            assert forgotten in migrations["pending"]
        finally:
            with own_conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO schema_migrations (filename) VALUES (%s) "
                    "ON CONFLICT DO NOTHING",
                    (forgotten,),
                )
            own_conn.commit()
            health_module._health_cache = None

    def test_the_public_probe_still_says_nothing(self, client):
        """/api/health is Render's health check and is unauthenticated; it
        must not start listing internals just because we added some."""
        body = client.get("/api/health").get_json()
        assert set(body.keys()) == {"status"}
