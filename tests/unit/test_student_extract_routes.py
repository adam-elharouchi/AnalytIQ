"""
tests/unit/test_student_extract_routes.py — the Phase 2 endpoints.

  POST /api/v1/student/sources/<id>/extract
  GET  /api/v1/student/sources/<id>/status
  PUT  /api/v1/student/pages/<id>/text
"""

from unittest.mock import MagicMock, patch

import pytest

import config
from services.student import job_errors

AUTH = {"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}


@pytest.fixture
def cursor():
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    cur.rowcount = 0
    return cur


@pytest.fixture
def student_cursor(cursor):
    with patch("blueprints.student.student_cursor") as sc:
        sc.return_value.__enter__.return_value = cursor
        sc.return_value.__exit__.return_value = False
        yield sc


@pytest.fixture
def task():
    """The Celery task, so no job is really enqueued."""
    with patch("workers.student_tasks.extract_source") as t:
        yield t


class TestStartExtraction:
    def test_unknown_source_is_404(self, client, student_cursor, cursor, task):
        cursor.fetchone.return_value = None
        assert client.post("/api/v1/student/sources/nope/extract", headers=AUTH).status_code == 404

    def test_queues_a_job_and_returns_202(self, client, student_cursor, cursor, task):
        cursor.fetchone.side_effect = [("uploaded", 3), (3,), (0,), (0,), ("job-1",)]
        resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 202
        body = resp.get_json()
        assert body["job_id"] == "job-1" and body["pages_queued"] == 3

    def test_nothing_left_to_extract_is_409(self, client, student_cursor, cursor, task):
        cursor.fetchone.side_effect = [("ready", 2), (0,)]
        resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 409

    def test_a_second_tap_returns_the_job_already_running(
        self, client, student_cursor, cursor, task
    ):
        """Idempotent: a double tap must not pay for the same pages twice."""
        cursor.fetchone.side_effect = [("extracting", 3), ("job-running", "running", False)]
        resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 202
        assert resp.get_json()["job_id"] == "job-running"

    def test_over_the_daily_limit_is_429_with_the_limit_named(
        self, client, student_cursor, cursor, task, monkeypatch
    ):
        monkeypatch.setattr(config, "STUDENT_DAILY_PAGE_LIMIT", 10)
        # status, pending=5, used_today=8, used_month=8
        cursor.fetchone.side_effect = [("uploaded", 5), (5,), (8,), (8,)]
        resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 429
        body = resp.get_json()
        assert body["scope"] == "daily" and body["limit"] == 10
        assert "daily limit" in body["error"]

    def test_the_task_is_enqueued_not_run_inline_when_async_is_on(
        self, client, student_cursor, cursor, task, monkeypatch
    ):
        monkeypatch.setattr(config, "FEATURE_ASYNC_TASKS", True)
        cursor.fetchone.side_effect = [("uploaded", 1), (1,), (0,), (0,), ("job-9",)]
        client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        task.delay.assert_called_once_with("stu-1", "s-1", "job-9")

    def test_a_usage_counter_failure_refuses_the_scan(self, client, student_cursor, cursor, task):
        """Fail closed: an unreadable counter is when a runaway goes unnoticed."""
        cursor.fetchone.side_effect = [("uploaded", 2), (2,), Exception("db down")]
        cursor.execute.side_effect = [None, None, Exception("db down")]
        resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code in (429, 500)


class TestExtractionStatus:
    def test_unknown_source_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert client.get("/api/v1/student/sources/x/status", headers=AUTH).status_code == 404

    def test_reports_progress_and_the_job(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [
            ("extracting",),
            (4, 10),
            ("job-1", "running", None, "gemini", "flash", 100, 50, False),
        ]
        body = client.get("/api/v1/student/sources/s-1/status", headers=AUTH).get_json()
        assert body["pages_extracted"] == 4 and body["pages_total"] == 10
        assert body["job"]["status"] == "running" and body["job"]["tokens_in"] == 100

    def test_a_failure_reason_reaches_the_student(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [
            ("failed",),
            (0, 3),
            ("job-1", "failed", "Couldn't read page 2: it is blank.", None, None, None, None, False),
        ]
        body = client.get("/api/v1/student/sources/s-1/status", headers=AUTH).get_json()
        assert body["source_status"] == "failed"
        assert body["job"]["error"] == "Couldn't read page 2: it is blank."

    def test_a_vendor_error_stored_before_d063_never_reaches_the_student(
        self, client, student_cursor, cursor
    ):
        """The exact row production held on 2026-11-27."""
        raw = (
            "Every model failed (tried: gemini-flash-latest, gemini-2.5-flash). Last error: "
            "Gemini gemini-2.5-flash returned 402: Your prepayment credits are depleted."
        )
        cursor.fetchone.side_effect = [
            ("failed",),
            (0, 3),
            ("job-1", "failed", raw, None, None, None, None, False),
        ]
        body = client.get("/api/v1/student/sources/s-1/status", headers=AUTH).get_json()
        assert body["job"]["error"] == job_errors.SERVICE_DOWN

    def test_a_job_still_retrying_shows_no_error(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [
            ("extracting",),
            (0, 3),
            ("job-1", "queued", "Retrying: Gemini returned 503", None, None, None, None, False),
        ]
        body = client.get("/api/v1/student/sources/s-1/status", headers=AUTH).get_json()
        assert body["job"]["error"] is None

    def test_no_job_yet_is_not_an_error(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("uploaded",), (0, 2), None]
        body = client.get("/api/v1/student/sources/s-1/status", headers=AUTH).get_json()
        assert body["job"] is None


class TestEditPageText:
    def test_requires_text(self, client, student_cursor):
        assert (
            client.put("/api/v1/student/pages/p-1/text", json={}, headers=AUTH).status_code == 400
        )

    def test_rejects_a_non_string(self, client, student_cursor):
        resp = client.put(
            "/api/v1/student/pages/p-1/text", json={"extracted_text": 42}, headers=AUTH
        )
        assert resp.status_code == 400

    def test_rejects_an_enormous_body(self, client, student_cursor):
        resp = client.put(
            "/api/v1/student/pages/p-1/text",
            json={"extracted_text": "x" * 100_001},
            headers=AUTH,
        )
        assert resp.status_code == 413

    def test_unknown_page_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        resp = client.put(
            "/api/v1/student/pages/p-9/text", json={"extracted_text": "x"}, headers=AUTH
        )
        assert resp.status_code == 404

    def test_saving_marks_the_page_user_edited(self, client, student_cursor, cursor):
        """user_edited clears the review flag and tells Phase 3 to generate
        from the corrected text rather than the model's."""
        cursor.fetchone.return_value = ("p-1", 2, True)
        resp = client.put(
            "/api/v1/student/pages/p-1/text",
            json={"extracted_text": "corrected"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.get_json()["user_edited"] is True
        assert cursor.execute.call_args.args[1][0] == "corrected"

    def test_an_empty_string_is_a_valid_correction(self, client, student_cursor, cursor):
        """A blank page is a real answer; it must not be rejected as missing."""
        cursor.fetchone.return_value = ("p-1", 1, True)
        resp = client.put(
            "/api/v1/student/pages/p-1/text", json={"extracted_text": ""}, headers=AUTH
        )
        assert resp.status_code == 200


class TestSourceDetailReviewFlag:
    def test_a_low_confidence_page_is_flagged(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1", "Lecture", "page", "photos", "ready", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path", "h", "text", False, 0.4)]
        body = client.get("/api/v1/student/sources/s-1", headers=AUTH).get_json()
        assert body["pages"][0]["needs_review"] is True

    def test_a_confident_page_is_not_flagged(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1", "Lecture", "page", "photos", "ready", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path", "h", "text", False, 0.95)]
        body = client.get("/api/v1/student/sources/s-1", headers=AUTH).get_json()
        assert body["pages"][0]["needs_review"] is False

    def test_an_edited_page_is_never_flagged(self, client, student_cursor, cursor):
        """Once the student has corrected it, the model's confidence is moot."""
        cursor.fetchone.return_value = ("s-1", "Lecture", "page", "photos", "ready", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path", "h", "text", True, 0.1)]
        body = client.get("/api/v1/student/sources/s-1", headers=AUTH).get_json()
        assert body["pages"][0]["needs_review"] is False
