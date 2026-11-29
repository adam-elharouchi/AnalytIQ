"""Unit — what a student is told when a job fails (D-063)."""

from services.student import job_errors
from services.student.job_errors import SERVICE_DOWN, SOMETHING_WRONG, for_student


def test_the_production_402_becomes_a_sentence():
    raw = (
        "Every model failed (tried: gemini-flash-latest, gemini-2.5-flash). Last error: "
        "Gemini gemini-2.5-flash returned 402: Your prepayment credits are depleted."
    )
    assert for_student(raw, "failed") == SERVICE_DOWN


def test_a_missing_key_is_a_service_outage_not_a_config_leak():
    assert for_student("GEMINI_API_KEY is not configured", "failed") == SERVICE_DOWN


def test_a_crash_dump_is_hidden():
    assert for_student("KeyError: 'text'", "failed") == SOMETHING_WRONG
    assert for_student("line one\nline two", "failed") == SOMETHING_WRONG


def test_messages_written_for_the_student_pass_through():
    for msg in (
        "That would be 35 pages today, over your daily limit of 30.",
        "The photo is too blurry to read the numbers",
        "Could not generate from any part of this source",
        SERVICE_DOWN,
        SOMETHING_WRONG,
    ):
        assert for_student(msg, "failed") == msg


def test_only_a_failed_job_reports_anything():
    assert for_student("Retrying", "queued") is None
    assert for_student("anything", "running") is None
    assert for_student("anything", "done") is None
    assert for_student(None, "failed") is None


def test_the_sentences_never_name_the_vendor():
    for msg in (job_errors.SERVICE_DOWN, job_errors.SOMETHING_WRONG):
        assert "gemini" not in msg.lower() and "model" not in msg.lower()
