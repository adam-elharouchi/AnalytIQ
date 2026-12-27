"""
The worker's consumer: quiet when idle, and patient when Redis is out of
requests (D-074).

Set as ``worker_consumer`` in the Celery config rather than as flags on the
start command, so it holds however the worker is started. Render's dashboard
keeps its own copy of that command.
"""

import logging
import re
import time

from celery.worker import state
from celery.worker.consumer import Consumer as CeleryConsumer
from redis.exceptions import ResponseError

import config

logger = logging.getLogger(__name__)

_QUOTA_ERROR = re.compile(r"max (daily )?requests? limit exceeded", re.IGNORECASE)

#: Having run this long, the worker was working, not failing its first request.
_RECOVERED_AFTER_SECONDS = 600


def is_quota_error(exc):
    """Whether Redis refused a command because the plan's requests are used up."""
    return isinstance(exc, ResponseError) and bool(_QUOTA_ERROR.search(str(exc)))


class Consumer(CeleryConsumer):
    def __init__(self, *args, worker_options=None, **kwargs):
        # Gossip, mingle and heartbeats are how several workers keep track of
        # each other. There is one worker, and they cost a request every two
        # seconds.
        worker_options = dict(
            worker_options or {},
            without_gossip=True,
            without_mingle=True,
            without_heartbeat=True,
        )
        self._quota_reported = False
        super().__init__(*args, worker_options=worker_options, **kwargs)

    def start(self):
        """Run; if Redis is out of requests, wait and try again.

        Celery treats this refusal as unrecoverable and exits. Render restarts
        the worker, it exits again, and after a day of that Render suspends it,
        so it stays down even once the limit resets.
        """
        while True:
            began = time.monotonic()
            try:
                return super().start()
            except ResponseError as exc:
                if not is_quota_error(exc):
                    raise
                if time.monotonic() - began > _RECOVERED_AFTER_SECONDS:
                    self._quota_reported = False  # it had recovered: a new outage
                self._report_quota(exc)
                self._disconnect()
                self._wait(config.REDIS_QUOTA_RETRY_SECONDS)

    def _report_quota(self, exc):
        # Sentry turns ERROR logs into events. One per outage is an alert; one
        # every 15 minutes for weeks is noise.
        level = logging.WARNING if self._quota_reported else logging.ERROR
        self._quota_reported = True
        logger.log(
            level,
            "Redis has no requests left on its plan, so background jobs are paused. "
            "Trying again every %s seconds. Redis said: %s",
            config.REDIS_QUOTA_RETRY_SECONDS,
            exc,
        )

    def _disconnect(self):
        """What Celery does itself between losing a connection and retrying."""
        if self.connection:
            try:
                self.connection.collect()
            except Exception:
                logger.debug("Could not close the Redis connection", exc_info=True)
        self.on_close()
        self.blueprint.restart(self)

    def _wait(self, seconds):
        """Sleep, but still stop promptly when a deploy asks the worker to."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            state.maybe_shutdown()
            time.sleep(1)
