"""
tests/unit/test_job_dispatch.py — handing jobs to the worker (D-060).

Found on 2026-11-27, testing the native app's scan against production:

  1. Production's REDIS_URL is ``rediss://`` (TLS). Celery refuses that
     unless told how to check the certificate, so every ``.delay()`` raised
     ValueError. Every scan, generation and solve was a 500.
  2. The routes commit their job row *before* calling ``.delay()``. When the
     hand-off failed, the job stayed "queued" and the source stuck on
     "extracting" for good: a retry answered "already running" for a job no
     worker would ever see.

The TLS test builds Celery in a separate process with a ``rediss://`` URL and
touches its result backend, which is the exact line that raised in production.
"""

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from workers.celery_app import redis_tls_options

ROOT = Path(__file__).resolve().parents[2]
AUTH = {"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}


# ---------------------------------------------------------------------------
# 1. TLS
# ---------------------------------------------------------------------------


class TestRedisTls:
    def test_a_rediss_url_gets_verified_tls(self):
        import ssl

        assert redis_tls_options("rediss://:pw@host:6380/0") == {"ssl_cert_reqs": ssl.CERT_REQUIRED}

    def test_a_plain_redis_url_gets_none(self):
        assert redis_tls_options("redis://localhost:6379/0") is None
        assert redis_tls_options(None) is None

    def test_celery_accepts_a_rediss_url(self):
        """The production failure, reproduced: building the Redis result
        backend from a rediss:// URL raised before the fix. Nothing connects
        here — the check happens in the constructor."""
        script = (
            "from workers.celery_app import celery_app\n"
            "celery_app.backend\n"
            "print(int(celery_app.conf.broker_use_ssl['ssl_cert_reqs']))\n"
        )
        env = {
            "PATH": "/usr/bin:/bin",
            "FLASK_ENV": "testing",
            "REDIS_URL": "rediss://:secret@redis.invalid:6380/0",
            "PYTHONPATH": str(ROOT),
        }
        proc = subprocess.run(
            [sys.executable, "-c", script],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr[-2000:]
        assert "ssl_cert_reqs" not in proc.stderr
        import ssl

        assert proc.stdout.strip().splitlines()[-1] == str(int(ssl.CERT_REQUIRED))


# ---------------------------------------------------------------------------
# 2. A failed hand-off, and a job that never started
# ---------------------------------------------------------------------------


@pytest.fixture
def cursor():
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    return cur


@pytest.fixture
def student_cursor(cursor):
    with patch("blueprints.student.student_cursor") as sc:
        sc.return_value.__enter__.return_value = cursor
        sc.return_value.__exit__.return_value = False
        yield sc


@pytest.fixture
def async_on(monkeypatch):
    import config

    monkeypatch.setattr(config, "FEATURE_ASYNC_TASKS", True)


def _sql(cursor):
    """Every (statement, params) the route ran, flattened."""
    return [
        (c.args[0], c.args[1] if len(c.args) > 1 else None) for c in cursor.execute.call_args_list
    ]


def _ran(cursor, fragment, params=None):
    return any(fragment in sql and (params is None or p == params) for sql, p in _sql(cursor))


def _broken_task():
    task = MagicMock()
    task.name = "workers.student_tasks.x"
    task.delay.side_effect = ValueError("A rediss:// URL must have parameter ssl_cert_reqs")
    return task


class TestExtraction:
    def test_a_failed_hand_off_is_a_clear_503_and_nothing_is_left_stuck(
        self, client, student_cursor, cursor, async_on
    ):
        # status, pending=2, used today, used this month, new job id
        cursor.fetchone.side_effect = [("uploaded", 2), (2,), (0,), (0,), ("job-1",)]
        with patch("workers.student_tasks.extract_source", _broken_task()):
            resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 503
        body = resp.get_json()
        assert body["code"] == "queue_unavailable"
        assert "Your pages are saved" in body["error"]
        # The job is marked failed and the source goes back to where it was.
        assert _ran(cursor, "UPDATE student_jobs SET status = 'failed'")
        assert _ran(cursor, "UPDATE student_sources SET status = %s", ("uploaded", "s-1"))

    def test_a_job_queued_long_ago_is_written_off_and_a_new_one_starts(
        self, client, student_cursor, cursor, async_on
    ):
        """The stuck scan from production: "extracting", with a "queued" job
        no worker ever received. A retry must start over, not join it."""
        # status, in-flight row (queued, lost), pending=1, used, used, new id
        cursor.fetchone.side_effect = [
            ("extracting", 1),
            ("old-job", "queued", True),
            (1,),
            (0,),
            (0,),
            ("job-2",),
        ]
        task = MagicMock()
        task.name = "extract"
        with patch("workers.student_tasks.extract_source", task):
            resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 202
        assert resp.get_json()["job_id"] == "job-2"
        assert _ran(cursor, "WHERE id = %s AND status = 'queued'")
        task.delay.assert_called_once_with("stu-1", "s-1", "job-2")

    def test_a_job_that_is_actually_running_is_joined(
        self, client, student_cursor, cursor, async_on
    ):
        cursor.fetchone.side_effect = [("extracting", 1), ("live-job", "running", True)]
        with patch("workers.student_tasks.extract_source", MagicMock()):
            resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.status_code == 202
        assert resp.get_json() == {"job_id": "live-job", "status": "already running"}

    def test_a_recently_queued_job_is_joined(self, client, student_cursor, cursor, async_on):
        cursor.fetchone.side_effect = [("extracting", 1), ("new-job", "queued", False)]
        with patch("workers.student_tasks.extract_source", MagicMock()):
            resp = client.post("/api/v1/student/sources/s-1/extract", headers=AUTH)
        assert resp.get_json()["job_id"] == "new-job"


class TestGenerationAndSolve:
    def test_generation_hand_off_failure_is_503_and_the_source_is_ready_again(
        self, client, student_cursor, cursor, async_on
    ):
        # source status, extracted pages, new job id
        cursor.fetchone.side_effect = [("ready",), (3,), ("job-g",)]
        with patch("workers.student_tasks.generate_source", _broken_task()):
            resp = client.post("/api/v1/student/sources/s-1/generate", headers=AUTH, json={})
        assert resp.status_code == 503
        assert _ran(cursor, "UPDATE student_sources SET status = %s", ("ready", "s-1"))

    def test_solve_hand_off_failure_is_503(self, client, student_cursor, cursor, async_on):
        # mode/status, no job in flight, pages=1, used, used, new id
        cursor.fetchone.side_effect = [("problem", "uploaded"), None, (1,), (0,), (0,), ("job-s",)]
        with patch("workers.student_tasks.solve_problem", _broken_task()):
            resp = client.post("/api/v1/student/sources/s-1/solve", headers=AUTH)
        assert resp.status_code == 503
        assert _ran(cursor, "UPDATE student_sources SET status = %s", ("uploaded", "s-1"))
