"""
What a student is told when a background job fails (D-063).

A job's ``error`` column used to hold whatever the exception said, and the
API passed it straight through. In production that put this on a phone:
"Every model failed (tried: gemini-flash-latest, gemini-2.5-flash). Last
error: Gemini gemini-2.5-flash returned 402: Your prepayment credits are
depleted..." The student cannot act on any of it, and it names our vendor
and our billing state.

Two layers:

1. The worker writes a sentence meant for the student. The technical detail
   goes to the log, which is where we read it (``logger.error`` with
   ``exc_info``), not to the row.
2. The API runs every stored error through ``for_student`` on the way out.
   That covers rows written before layer 1 existed, and any writer that
   slips back to ``str(exc)``.

Messages we wrote for the student on purpose (the daily limit, "these pages
couldn't be read", a solver's "the photo is too blurry to read") pass
through unchanged.
"""

SERVICE_DOWN = (
    "AnalytIQ's reading service isn't answering right now. Your pages are safe; "
    "try again in a few minutes."
)
SOMETHING_WRONG = "Something went wrong on our side. Your pages are safe; try again."

# How raw provider and infrastructure failures begin. Anything stored with
# one of these prefixes was never meant for a student.
_RAW_PROVIDER = (
    "Every model failed",
    "GEMINI_API_KEY",
    "Gemini ",
    "Retrying",
)
_RAW_CRASH = (
    "Traceback",
    "Error:",
    "Exception:",
)


def for_student(error, status):
    """The sentence the API shows for a job's stored ``error``.

    Only a failed job has anything to report: a queued job retrying after a
    provider hiccup is still on its way, and saying so would be noise.
    """
    if not error or status != "failed":
        return None
    text = str(error).strip()
    if text.startswith(_RAW_PROVIDER):
        return SERVICE_DOWN
    if any(marker in text for marker in _RAW_CRASH) or "\n" in text:
        return SOMETHING_WRONG
    return text
