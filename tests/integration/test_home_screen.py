"""
Integration — GET /home on a real database (D-072).

Two things a mocked cursor cannot show: that days are counted where the
student is rather than in UTC, and that a thumbnail id belongs to the scan's
own first photo. The time zone arithmetic is Postgres's, so Postgres runs it.
"""

import datetime
import uuid
from unittest.mock import patch

import pytest

from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)
from tests.integration.test_student_worker_jobs import student  # noqa: F401 - fixture

UTC = datetime.timezone.utc
HOUR = datetime.timedelta(hours=1)

# Twelve hours from UTC, so a local day always starts at 12:00 UTC: there is
# always a stretch that is "today" here and not in UTC, or the reverse,
# whatever time the tests run.
FAR = "Etc/GMT+12"


def _home(client, user_id, tz=None):
    resp = client.get(
        "/api/v1/student/home",
        query_string={"tz": tz} if tz else {},
        headers={"X-Test-User-ID": user_id, "X-Test-User-Role": "student"},
    )
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def _source(conn, user_id, kind="photos", paths=("1_page.jpg",), mode="page"):
    sid = str(uuid.uuid4())
    pages = []
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_sources (id, user_id, title, mode, kind, status, page_count) "
            "VALUES (%s, %s, 'Lecture', %s, %s, 'ready', %s)",
            (sid, user_id, mode, kind, len(paths)),
        )
        for n, path in reversed(list(enumerate(paths, 1))):  # not in page order
            cur.execute(
                "INSERT INTO student_source_pages (user_id, source_id, page_no, storage_path) "
                "VALUES (%s, %s, %s, %s) RETURNING id",
                (user_id, sid, n, path and f"students/{user_id}/{sid}/{path}"),
            )
            pages.insert(0, cur.fetchone()[0])
    conn.commit()
    return sid, pages


def _review(conn, user_id, *times):
    """A card, reviewed at each of these moments (stored as the app stores them)."""
    sid, _ = _source(conn, user_id)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_cards (user_id, source_id, type, front, back, source_quote) "
            "VALUES (%s, %s, 'basic', 'Q', 'A', 'A') RETURNING id",
            (user_id, sid),
        )
        card = cur.fetchone()[0]
        for t in times:
            cur.execute(
                "INSERT INTO student_card_reviews (user_id, card_id, rating, reviewed_at) "
                "VALUES (%s, %s, 3, %s)",
                (user_id, card, t.astimezone(UTC).replace(tzinfo=None)),
            )
    conn.commit()


def _utc_midnight(now):
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def test_two_evenings_in_a_row_are_a_streak_of_two(client, own_conn, student):  # noqa: F811
    """The bug: they could fall on one UTC day, or on two with a gap between."""
    now = datetime.datetime.now(UTC)
    midnight = _utc_midnight(now)
    if now.hour >= 12:  # either side of the local midnight, both on one UTC day
        times = midnight + 11 * HOUR, midnight + 12 * HOUR
    else:  # two local days running, with a UTC day missing between them
        times = midnight - 35 * HOUR, midnight
    _review(own_conn, student, *times)

    assert _home(client, student, FAR)["streak_days"] == 2
    assert _home(client, student)["streak_days"] == 1, "UTC days, for callers that send no zone"


def test_reviewed_today_follows_the_students_midnight(client, own_conn, student):  # noqa: F811
    now = datetime.datetime.now(UTC)
    midnight = _utc_midnight(now)
    if now.hour >= 12:  # this morning in UTC was yesterday there
        _review(own_conn, student, midnight + 6 * HOUR)
        here, utc = 0, 1
    else:  # last evening and this midnight in UTC are one day there
        _review(own_conn, student, midnight - 6 * HOUR, midnight)
        here, utc = 2, 1

    assert _home(client, student, FAR)["reviewed_today"] == here
    assert _home(client, student)["reviewed_today"] == utc


@pytest.mark.parametrize(
    "tz", ["America/New_York", "Asia/Kolkata", "Not/AZone", "../../etc/passwd"]
)
def test_any_time_zone_name_gets_a_home_screen(client, own_conn, student, tz):  # noqa: F811
    _review(own_conn, student, datetime.datetime.now(UTC))
    assert _home(client, student, tz)["streak_days"] == 1


def test_a_scan_carries_its_first_photo_and_what_a_tap_needs(
    client, own_conn, student  # noqa: F811
):
    sid, pages = _source(own_conn, student, paths=("1_page.jpg", "2_page.jpg"))
    row = _home(client, student)["recent_sources"][0]
    assert row["id"] == sid
    assert row["thumb_page_id"] == pages[0]
    assert (row["mode"], row["kind"], row["cards"], row["exercises"]) == ("page", "photos", 0, 0)


def test_a_pdf_has_no_thumbnail(client, own_conn, student):  # noqa: F811
    _source(own_conn, student, kind="pdf", paths=("source.pdf", "source.pdf"))
    assert _home(client, student)["recent_sources"][0]["thumb_page_id"] is None


def test_another_students_thumbnail_is_a_404(client, own_conn, student):  # noqa: F811
    _, pages = _source(own_conn, student)
    other = {"X-Test-User-ID": make_user_id(), "X-Test-User-Role": "student"}
    with patch("blueprints.student.storage.download_student_file") as download:
        resp = client.get(f"/api/v1/student/pages/{pages[0]}/thumbnail", headers=other)
    assert resp.status_code == 404
    download.assert_not_called()
