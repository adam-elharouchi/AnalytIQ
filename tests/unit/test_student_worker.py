"""
tests/unit/test_student_worker.py — the extraction job and the usage limits.

The contract under test is spec §5.4's "a scan is never lost" and spec §12's
"a provider failure retries, falls back, and never leaves a job stuck in
extracting". A job that dies silently with the source still marked `extracting`
is the specific failure these tests exist to prevent.
"""

from unittest.mock import MagicMock, patch

import pytest

import config
from services.student import job_errors, provider, usage
from workers import student_tasks


@pytest.fixture
def cursor():
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    return cur


@pytest.fixture
def db(cursor):
    with patch("workers.student_tasks.student_cursor") as sc:
        sc.return_value.__enter__.return_value = cursor
        sc.return_value.__exit__.return_value = False
        yield sc


def _statements(cursor):
    return " ".join(str(c) for c in cursor.execute.call_args_list)


class TestUsageLimits:
    def test_under_the_limit_passes(self, cursor):
        cursor.fetchone.side_effect = [(5,), (100,)]
        usage.check_allowance(cursor, "stu-1", 3)  # no raise

    def test_over_the_daily_limit_raises(self, cursor, monkeypatch):
        monkeypatch.setattr(config, "STUDENT_DAILY_PAGE_LIMIT", 10)
        cursor.fetchone.side_effect = [(9,), (9,)]
        with pytest.raises(usage.UsageLimitExceeded) as exc:
            usage.check_allowance(cursor, "stu-1", 5)
        assert exc.value.scope == "daily"

    def test_over_the_monthly_cap_raises(self, cursor, monkeypatch):
        monkeypatch.setattr(config, "STUDENT_DAILY_PAGE_LIMIT", 1000)
        monkeypatch.setattr(config, "STUDENT_MONTHLY_PAGE_CAP", 50)
        cursor.fetchone.side_effect = [(0,), (49,)]
        with pytest.raises(usage.UsageLimitExceeded) as exc:
            usage.check_allowance(cursor, "stu-1", 5)
        assert exc.value.scope == "monthly"

    def test_an_unreadable_counter_fails_closed(self, cursor):
        """Refuse rather than wave through — a broken counter is exactly when
        a runaway would otherwise go unnoticed."""
        cursor.execute.side_effect = Exception("database unavailable")
        with pytest.raises(usage.UsageLimitExceeded):
            usage.check_allowance(cursor, "stu-1", 1)

    def test_zero_pages_needs_no_allowance(self, cursor):
        usage.check_allowance(cursor, "stu-1", 0)
        cursor.execute.assert_not_called()

    def test_recording_zero_pages_writes_nothing(self, cursor):
        usage.record_pages(cursor, "stu-1", 0)
        cursor.execute.assert_not_called()

    def test_recording_pages_upserts_todays_row(self, cursor):
        usage.record_pages(cursor, "stu-1", 4)
        assert "ON CONFLICT (user_id, date)" in _statements(cursor)


class TestExtractJob:
    def test_a_missing_source_fails_the_job_not_the_worker(self, db, cursor):
        cursor.fetchone.return_value = None
        task = student_tasks.extract_source
        result = task.run("stu-1", "gone", "job-1")
        assert result["ok"] is False
        assert "failed" in _statements(cursor)

    def test_no_pages_marks_the_source_failed(self, db, cursor):
        cursor.fetchone.return_value = ("photos", 0)
        cursor.fetchall.return_value = []
        result = student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        assert result["ok"] is False
        assert "No pages to extract" in _statements(cursor)

    def test_a_text_layer_pdf_records_zero_tokens(self, db, cursor):
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "students/stu-1/s-1/source.pdf", None, None)]
        with patch("core.storage.download_student_file", return_value=b"%PDF-fake"), patch(
            "services.student.extract.extract_pdf_source",
            return_value=(
                [
                    {
                        "page_text": "free text",
                        "headings": [],
                        "formulas": [],
                        "tables": [],
                        "diagram_notes": "",
                        "confidence": 0.95,
                    }
                ],
                {"provider": "pypdf", "model": "text-layer", "tokens_in": 0, "tokens_out": 0},
            ),
        ):
            result = student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        assert result["ok"] is True and result["tokens_in"] == 0
        assert result["provider"] == "pypdf"

    def test_a_successful_run_marks_the_source_ready(self, db, cursor):
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path.pdf", None, None)]
        with patch("core.storage.download_student_file", return_value=b"%PDF-"), patch(
            "services.student.extract.extract_pdf_source",
            return_value=(
                [
                    {
                        "page_text": "x",
                        "headings": [],
                        "formulas": [],
                        "tables": [],
                        "diagram_notes": "",
                        "confidence": 0.9,
                    }
                ],
                {"provider": "pypdf", "model": "text-layer", "tokens_in": 0, "tokens_out": 0},
            ),
        ):
            student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        assert "'ready'" in _statements(cursor)

    def test_an_already_extracted_page_is_not_paid_for_twice(self, db, cursor):
        cursor.fetchone.return_value = ("photos", 1)
        # Page already has extracted_text.
        cursor.fetchall.return_value = [("p-1", 1, "path.jpg", "hash", "already done")]
        with patch("services.student.extract.extract_image_page") as ex:
            result = student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        ex.assert_not_called()
        assert result["pages"] == 0

    def test_an_identical_earlier_scan_is_reused(self, db, cursor):
        """Spec §5.6: the same page is never processed twice."""
        cursor.fetchone.side_effect = [
            ("photos", 1),  # source
            ("cached text", [], [], [], "", 0.9),  # _cached_extraction hit
        ]
        cursor.fetchall.return_value = [("p-1", 1, "path.jpg", "samehash", None)]
        with patch("services.student.extract.extract_image_page") as ex:
            student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        ex.assert_not_called()
        assert "cached text" in _statements(cursor)

    def test_provider_unavailable_never_leaves_the_job_stuck_extracting(self, db, cursor):
        """Spec §12, named explicitly: never stuck in `extracting`."""
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path.pdf", None, None)]

        task = student_tasks.extract_source
        with patch("core.storage.download_student_file", return_value=b"%PDF-"), patch(
            "services.student.extract.extract_pdf_source",
            side_effect=provider.ProviderUnavailable("every model failed"),
        ), patch.object(
            task, "retry", side_effect=RuntimeError("retry budget spent")
        ), patch.object(
            type(task.request), "retries", 99, create=True
        ):
            result = task.run("stu-1", "s-1", "job-1")

        statements = _statements(cursor)
        assert result["ok"] is False
        assert "'failed'" in statements
        assert "extracting" not in statements.split("'failed'")[-1]

    def test_a_provider_outage_stores_a_sentence_for_the_student_not_the_vendor_error(
        self, db, cursor
    ):
        """D-063: production stored "...returned 402: Your prepayment credits
        are depleted" and the phone showed it."""
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path.pdf", None, None)]
        raw = "Every model failed (tried: gemini-2.5-flash). Last error: returned 402: credits depleted"

        task = student_tasks.extract_source
        with patch("core.storage.download_student_file", return_value=b"%PDF-"), patch(
            "services.student.extract.extract_pdf_source",
            side_effect=provider.ProviderUnavailable(raw),
        ), patch.object(
            task, "retry", side_effect=RuntimeError("retry budget spent")
        ), patch.object(
            type(task.request), "retries", 99, create=True
        ):
            task.run("stu-1", "s-1", "job-1")

        statements = _statements(cursor)
        assert job_errors.SERVICE_DOWN in statements
        assert "402" not in statements and "gemini" not in statements.lower()

    def test_a_provider_hiccup_being_retried_does_not_store_the_vendor_error(self, db, cursor):
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path.pdf", None, None)]

        task = student_tasks.extract_source
        with patch("core.storage.download_student_file", return_value=b"%PDF-"), patch(
            "services.student.extract.extract_pdf_source",
            side_effect=provider.ProviderUnavailable("Gemini returned 403: key leaked"),
        ), patch.object(task, "retry", side_effect=RuntimeError("retrying")), patch.object(
            type(task.request), "retries", 0, create=True
        ):
            with pytest.raises(RuntimeError):
                task.run("stu-1", "s-1", "job-1")

        assert "403" not in _statements(cursor)

    def test_an_unexpected_error_is_recorded_not_swallowed(self, db, cursor, caplog):
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path.pdf", None, None)]
        with patch(
            "core.storage.download_student_file", side_effect=ValueError("storage exploded")
        ):
            result = student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        assert result["ok"] is False
        # The student gets a sentence; we get the detail, in the log.
        assert job_errors.SOMETHING_WRONG in _statements(cursor)
        assert "storage exploded" not in _statements(cursor)
        assert "storage exploded" in caplog.text

    def test_an_unreadable_pdf_fails_the_source_cleanly(self, db, cursor):
        cursor.fetchone.return_value = ("pdf", 1)
        cursor.fetchall.return_value = [("p-1", 1, "path.pdf", None, None)]
        with patch("core.storage.download_student_file", return_value=None):
            result = student_tasks.extract_source.run("stu-1", "s-1", "job-1")
        assert result["ok"] is False
        assert "'failed'" in _statements(cursor)


class TestMediaTypes:
    @pytest.mark.parametrize(
        "path,expected",
        [
            ("students/u/s/1.jpg", "image/jpeg"),
            ("students/u/s/1.png", "image/png"),
            ("students/u/s/1.heic", "image/heic"),
            ("students/u/s/source.pdf", "application/pdf"),
            ("students/u/s/weird", "image/jpeg"),
        ],
    )
    def test_media_type_is_derived_from_the_stored_name(self, path, expected):
        assert student_tasks._media_type_for(path) == expected
