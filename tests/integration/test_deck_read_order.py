"""
Integration — the deck never reports "done" with cards still invisible (D-062).

Found testing the native app against production: right after Make cards the
app said "No cards came out of these pages" while three cards existed. The
deck route counted the cards, then read the job status, as two statements. A
poll that landed while the worker was committing saw zero cards, then 'done'.

This test reproduces the interleaving on a real database. A "worker"
connection holds the cards and status='done' uncommitted. The deck request
runs on a real student cursor, and the worker commits at the worst possible
moment: straight after the request's first read past the source row.
Whatever order the route reads in, it must never answer done-with-no-cards.
"""

from contextlib import contextmanager
from unittest.mock import patch

import pytest

from core.student_db import student_cursor as real_student_cursor
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)
from tests.integration.test_student_worker_jobs import (  # noqa: F401 - fixture
    _make_job,
    _make_source,
    student,
)


@pytest.fixture
def worker_conn(pool):  # noqa: F811
    """A separate connection, like the Celery worker's."""
    conn = pool.getconn()
    conn.autocommit = False
    yield conn
    conn.rollback()
    pool.putconn(conn)


def test_a_commit_between_reads_never_looks_like_done_with_no_cards(
    client, own_conn, worker_conn, student  # noqa: F811
):
    source_id = _make_source(own_conn, student, pages=1, status="generating")
    job_id = _make_job(own_conn, student, source_id, "generate")

    # The worker's final transaction, prepared and not yet committed.
    with worker_conn.cursor() as cur:
        for n in range(3):
            cur.execute(
                """INSERT INTO student_cards
                       (user_id, source_id, source_page_id, type, front, back, source_quote)
                   VALUES (%s, %s, %s, 'basic', %s, 'B', 'A real sentence from the page.')""",
                (student, source_id, f"{source_id}_p1", f"Front {n}"),
            )
        cur.execute(
            "UPDATE student_jobs SET status = 'done', items_generated = 3 WHERE id = %s",
            (job_id,),
        )

    reads = {"n": 0}

    class CommitMidRequest:
        """Wraps the route's real cursor; commits the worker after read #2."""

        def __init__(self, cur):
            self._cur = cur

        def execute(self, *args, **kwargs):
            result = self._cur.execute(*args, **kwargs)
            reads["n"] += 1
            if reads["n"] == 2:  # read 1 is the source row
                worker_conn.commit()
            return result

        def __getattr__(self, name):
            return getattr(self._cur, name)

    @contextmanager
    def instrumented(user_id=None, commit=True):
        with real_student_cursor(user_id=student, commit=commit) as cur:
            yield CommitMidRequest(cur)

    with patch("blueprints.student.student_cursor", instrumented):
        body = client.get(
            f"/api/v1/student/sources/{source_id}/deck",
            headers={"X-Test-User-ID": student, "X-Test-User-Role": "student"},
        ).get_json()

    status = (body.get("generation") or {}).get("status")
    assert not (
        status == "done" and body["cards"] == []
    ), "the deck said generation is done while showing no cards"
