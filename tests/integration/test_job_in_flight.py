"""
Integration — finding the job already working on a source (D-060), on a real
database, as the student_api role under RLS.

The unit tests prove the control flow with a mocked cursor, which accepts any
SQL. This proves the SQL: ``make_interval`` on CI's Postgres 14, the status
values the CHECK constraint allows, and that the write-off really lands.
"""

import uuid

import pytest

from blueprints.student import JOB_LOST_AFTER_MINUTES, LOST_JOB_ERROR, _job_in_flight
from core.student_db import student_cursor
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)
from tests.integration.test_student_worker_jobs import student  # noqa: F401 - fixture


def _new_id():
    return str(uuid.uuid4())


@pytest.fixture
def source(own_conn, student):  # noqa: F811
    sid = _new_id()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_sources (id, user_id, mode, kind, status, page_count) "
            "VALUES (%s, %s, 'page', 'photos', 'extracting', 1)",
            (sid, student),
        )
    own_conn.commit()
    return sid


def _job(own_conn, user_id, source_id, status, minutes_ago):
    jid = _new_id()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO student_jobs (id, user_id, source_id, type, status, created_at) "
            "VALUES (%s, %s, %s, 'extract', %s, CURRENT_TIMESTAMP - make_interval(mins => %s))",
            (jid, user_id, source_id, status, minutes_ago),
        )
    own_conn.commit()
    return jid


def _status(own_conn, job_id):
    with own_conn.cursor() as cur:
        cur.execute("SELECT status, error FROM student_jobs WHERE id = %s", (job_id,))
        return cur.fetchone()


def test_a_fresh_queued_job_is_in_flight(own_conn, student, source):  # noqa: F811
    jid = _job(own_conn, student, source, "queued", 1)
    with student_cursor(student) as cur:
        assert _job_in_flight(cur, source, "extract") == jid
    assert _status(own_conn, jid)[0] == "queued"


def test_a_job_queued_too_long_ago_is_written_off(own_conn, student, source):  # noqa: F811
    jid = _job(own_conn, student, source, "queued", JOB_LOST_AFTER_MINUTES + 5)
    with student_cursor(student) as cur:
        assert _job_in_flight(cur, source, "extract") is None
    assert _status(own_conn, jid) == ("failed", LOST_JOB_ERROR)


def test_a_long_running_job_is_left_alone(own_conn, student, source):  # noqa: F811
    """Only "queued" jobs are written off: a running one has a worker on it."""
    jid = _job(own_conn, student, source, "running", JOB_LOST_AFTER_MINUTES + 5)
    with student_cursor(student) as cur:
        assert _job_in_flight(cur, source, "extract") == jid
    assert _status(own_conn, jid)[0] == "running"
