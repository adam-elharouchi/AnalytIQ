"""
tests/unit/test_queue_dependencies.py — the job queue's libraries agree (D-061).

The first Render worker crashed on start with:

    kombu.exceptions.VersionMismatch: Redis transport requires redis-py
    versions 6.1.0 or later. You have 5.0.1

celery was pinned and redis was pinned, but kombu (celery's transport) was
not, so a fresh install took kombu 5.7, which refuses redis-py 5. Nothing in
the suite opened a Redis connection, so nothing noticed. These tests run the
same check kombu runs when a worker or a ``.delay()`` connects, with no server.
"""

import re
import types
from pathlib import Path

REQUIREMENTS = Path(__file__).resolve().parents[2] / "requirements.txt"


def test_kombu_accepts_the_installed_redis_client():
    """The exact call that raised on Render. No Redis server is needed: kombu
    checks the client library's version before it connects."""
    from kombu.transport import redis as kombu_redis

    stub = types.SimpleNamespace(global_keyprefix=None)
    kombu_redis.Channel._get_client(stub)  # raises VersionMismatch if they disagree


def test_kombu_is_pinned_next_to_celery_and_redis():
    """Unpinned, kombu floats to whatever is newest on the next deploy."""
    pins = {}
    for line in REQUIREMENTS.read_text().splitlines():
        m = re.match(r"^([A-Za-z0-9_.-]+)==([^\s#]+)", line.strip())
        if m:
            pins[m.group(1).lower()] = m.group(2)
    assert {"celery", "kombu", "redis"} <= pins.keys(), pins
