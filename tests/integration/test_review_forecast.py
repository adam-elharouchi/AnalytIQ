"""
Integration — the reminder forecast (N5, D-069) on a real database, as the
student under RLS.

The app schedules reminders on the phone and asks how many cards will be due
at each reminder time. The count must match the review queue's: active cards
that were never reviewed or are due by then. A mocked cursor accepts any SQL,
so this runs the real query (unnest of a timestamp array, ordinality) on
Postgres 14.
"""

import uuid
from datetime import datetime, timedelta, timezone

from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)
from tests.integration.test_student_worker_jobs import student  # noqa: F401 - fixture

HEADERS = {"X-Test-User-Role": "student"}


def _cards(own_conn, user_id):
    """One new card, one due in 2 days, one due in 5, one suspended."""
    sid = str(uuid.uuid4())
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_sources (id, user_id, mode, kind, status, page_count) "
            "VALUES (%s, %s, 'page', 'photos', 'ready', 1)",
            (sid, user_id),
        )
        ids = []
        for status in ("active", "active", "active", "suspended"):
            cur.execute(
                "INSERT INTO student_cards (user_id, source_id, type, front, back, source_quote, status) "
                "VALUES (%s, %s, 'basic', 'F', 'B', 'q', %s) RETURNING id",
                (user_id, sid, status),
            )
            ids.append(cur.fetchone()[0])
        for card_id, days in ((ids[1], 2), (ids[2], 5), (ids[3], 0)):
            cur.execute(
                "INSERT INTO student_card_state (card_id, user_id, due_at) "
                "VALUES (%s, %s, (now() at time zone 'utc') + make_interval(days => %s))",
                (card_id, user_id, days),
            )
    own_conn.commit()


def _at(days):
    return (datetime.now(timezone.utc) + timedelta(days=days, hours=1)).isoformat()


def test_counts_what_will_be_due_at_each_reminder(client, own_conn, student):  # noqa: F811
    _cards(own_conn, student)
    times = [_at(0), _at(2), _at(5)]
    resp = client.get(
        "/api/v1/student/review/forecast",
        query_string=[("at", t) for t in times],
        headers={**HEADERS, "X-Test-User-ID": student},
    )
    assert resp.status_code == 200
    assert [f["due"] for f in resp.get_json()["forecast"]] == [1, 2, 3]
    assert [f["at"] for f in resp.get_json()["forecast"]] == times


def test_a_time_without_a_zone_is_refused(client, student):  # noqa: F811
    resp = client.get(
        "/api/v1/student/review/forecast?at=2026-12-01T18:00:00",
        headers={**HEADERS, "X-Test-User-ID": student},
    )
    assert resp.status_code == 400


def test_a_reminder_time_in_another_zone_is_compared_as_the_same_instant(
    client, own_conn, student
):  # noqa: F811
    """A phone in UTC+5 sends its local time. Read without the conversion, its
    wall clock is five hours ahead, and a card due in three hours would be
    counted at a reminder two hours away."""
    sid = str(uuid.uuid4())
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_sources (id, user_id, mode, kind, status, page_count) "
            "VALUES (%s, %s, 'page', 'photos', 'ready', 1)",
            (sid, student),
        )
        cur.execute(
            "INSERT INTO student_cards (user_id, source_id, type, front, back, source_quote) "
            "VALUES (%s, %s, 'basic', 'F', 'B', 'q') RETURNING id",
            (student, sid),
        )
        card = cur.fetchone()[0]
        cur.execute(
            "INSERT INTO student_card_state (card_id, user_id, due_at) "
            "VALUES (%s, %s, (now() at time zone 'utc') + interval '3 hours')",
            (card, student),
        )
    own_conn.commit()
    in_two_hours_utc5 = (datetime.now(timezone.utc) + timedelta(hours=2)).astimezone(
        timezone(timedelta(hours=5))
    )
    resp = client.get(
        "/api/v1/student/review/forecast",
        query_string={"at": in_two_hours_utc5.isoformat()},
        headers={**HEADERS, "X-Test-User-ID": student},
    )
    assert resp.get_json()["forecast"][0]["due"] == 0
