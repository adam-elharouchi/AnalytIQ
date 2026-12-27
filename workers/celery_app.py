"""
Celery Application Configuration for AnalytIQ
Handles async task processing for PDF operations and email sending
"""

import logging
import ssl

from celery import Celery
from celery.schedules import crontab
from celery.signals import celeryd_init
import config
from workers import redis_transport

logger = logging.getLogger(__name__)

# Before anything connects: ask Redis for work far less often (D-075).
redis_transport.install()

# Redis URL for broker and result backend
REDIS_URL = config.REDIS_URL


def redis_tls_options(url):
    """TLS settings for a ``rediss://`` URL, or None for plain ``redis://``.

    Celery refuses a ``rediss://`` URL that does not say how to check the
    server's certificate. Production's Redis is TLS, so before this every
    ``.delay()`` raised ValueError ("A rediss:// URL must have parameter
    ssl_cert_reqs"). The scan route had already written its job row and
    returned a 500, which left the source stuck on "extracting" (seen in the
    Render logs on 2026-11-27; D-060).

    CERT_REQUIRED, not CERT_NONE: the certificate is verified, as it should
    be for a connection that carries the job queue.
    """
    if (url or "").startswith("rediss://"):
        return {"ssl_cert_reqs": ssl.CERT_REQUIRED}
    return None


# Initialize Celery
celery_app = Celery(
    "analytiq",
    broker=REDIS_URL,
    backend=REDIS_URL,
    include=["workers.tasks", "workers.student_tasks"],  # task modules
)

_tls = redis_tls_options(REDIS_URL)
if _tls:
    celery_app.conf.broker_use_ssl = _tls
    celery_app.conf.redis_backend_use_ssl = _tls

# Celery Configuration
celery_app.conf.update(
    # Task serialization
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    # Task execution
    task_track_started=True,
    task_time_limit=300,  # 5 minutes max per task
    task_soft_time_limit=240,  # 4 minutes soft limit
    # Result backend
    result_expires=3600,  # Results expire after 1 hour
    result_backend_transport_options={"master_name": "mymaster"},
    # Worker configuration
    worker_consumer="workers.consumer:Consumer",
    worker_prefetch_multiplier=4,
    worker_max_tasks_per_child=1000,
    # Retry configuration
    task_acks_late=True,
    task_reject_on_worker_lost=True,
)

# Task routes (optional - for multiple queues)
celery_app.conf.task_routes = {
    "workers.tasks.process_pdf_and_extract_text": {"queue": "pdf_processing"},
    "workers.tasks.generate_exercises_async": {"queue": "ai_tasks"},
    "workers.tasks.send_email_async": {"queue": "emails"},
    "workers.tasks.compute_exercise_quality_scores": {"queue": "ai_tasks"},
    # Student extraction gets its own queue so a backlog of scans cannot sit
    # behind professor work, and so its concurrency can be tuned against the
    # AI budget independently (docs/DECISIONS.md D-007).
    "workers.student_tasks.extract_source": {"queue": "student_extract"},
    "workers.student_tasks.generate_source": {"queue": "student_extract"},
    # Phase 4b added this one and did not route it, so it fell to the default
    # `celery` queue — it ran, but behind whatever professor work was queued,
    # which is the exact thing the separate queue above exists to prevent.
    "workers.student_tasks.solve_problem": {"queue": "student_extract"},
}

# Periodic task schedule (requires celery beat)
celery_app.conf.beat_schedule = {
    "cleanup-expired-lti-sessions-daily": {
        "task": "workers.tasks.cleanup_expired_lti_sessions",
        "schedule": 86400,  # once per day (seconds)
    },
    "compute-exercise-quality": {
        "task": "workers.tasks.compute_exercise_quality_scores",
        "schedule": crontab(hour="*/6"),  # every 6 hours
        "options": {"queue": "ai_tasks"},
    },
}


@celeryd_init.connect
def start_error_reporting(**_):
    """Turn Sentry on in the worker.

    Only the web app ever did, so the worker's crashes were reported nowhere.
    Local variables are left out: in this process they hold students' pages
    and answers.
    """
    from core.sentry import init_sentry

    try:
        init_sentry(logger=logger, include_local_variables=False)
    except Exception:
        logger.warning("Sentry could not start; the worker runs without it", exc_info=True)


if __name__ == "__main__":
    celery_app.start()
