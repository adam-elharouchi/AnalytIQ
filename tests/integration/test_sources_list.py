"""
Integration — the Decks list (GET /sources) on a real database (D-068).

The app stops re-checking a scan that has been "in progress" too long, so a
scan stuck since an outage doesn't poll forever. It timed that from when the
scan was *created*, so an old scan retried today never refreshed: the list
said "Making cards…" after the cards were made. The list now carries
`updated_at`, which every status change stamps, and the app times from that.
"""

import uuid
from datetime import datetime

from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)
from tests.integration.test_student_worker_jobs import student  # noqa: F401 - fixture

HEADERS = {"X-Test-User-Role": "student"}


def _old_source_retried_now(own_conn, user_id):
    """A scan created two days ago whose status changed just now."""
    sid = str(uuid.uuid4())
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_sources (id, user_id, mode, kind, status, page_count, created_at, updated_at) "
            "VALUES (%s, %s, 'page', 'photos', 'generating', 1, "
            "CURRENT_TIMESTAMP - interval '2 days', CURRENT_TIMESTAMP - interval '2 days')",
            (sid, user_id),
        )
        # What the generate route does on a retry.
        cur.execute(
            "UPDATE student_sources SET status = 'generating', updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (sid,),
        )
    own_conn.commit()
    return sid


def test_the_list_says_when_a_scan_last_changed(client, own_conn, student):  # noqa: F811
    sid = _old_source_retried_now(own_conn, student)
    body = client.get(
        "/api/v1/student/sources", headers={**HEADERS, "X-Test-User-ID": student}
    ).get_json()
    row = next(s for s in body["sources"] if s["id"] == sid)
    created = datetime.fromisoformat(row["created_at"])
    updated = datetime.fromisoformat(row["updated_at"])
    assert (
        updated - created
    ).total_seconds() > 24 * 3600, "updated_at should be the retry, not the creation"
