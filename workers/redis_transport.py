"""
Celery's Redis transport, asking Redis for less (D-074).

Production's Redis is Upstash's free plan: 500,000 requests a month, after
which every request is refused. Stock kombu spends that in about four days
without running a single job, because it asks "any work?" once a second and
the second is hard-coded. These subclasses change two numbers and nothing else.

Waiting longer does not make jobs start later. BRPOP is a blocking read:
Redis answers the moment a job is pushed, and the wait only bounds how long it
holds the line open when there is none.
"""

from kombu.transport import TRANSPORT_ALIASES
from kombu.transport import redis as kombu_redis

#: Seconds one BRPOP may wait. An idle worker finishes its current wait before
#: it stops, and Render kills a service 30 seconds after asking it to stop, so
#: this must stay comfortably below 30.
BRPOP_WAIT_SECONDS = 20

#: kombu looks for jobs a dead worker left behind on every Nth 10-second tick.
#: Such a job only counts as abandoned after an hour, so every 10 minutes is
#: plenty. Stock is 10 (every 100 seconds, about five requests each).
RESTORE_EVERY_N_TICKS = 60


class QoS(kombu_redis.QoS):
    def restore_visible(self, start=0, num=10, interval=RESTORE_EVERY_N_TICKS):
        return super().restore_visible(start=start, num=num, interval=interval)


class Channel(kombu_redis.Channel):
    QoS = QoS

    def _brpop_start(self, timeout=BRPOP_WAIT_SECONDS):
        return super()._brpop_start(timeout=timeout)


class Transport(kombu_redis.Transport):
    Channel = Channel


def install():
    """Use this transport for ``redis://`` and ``rediss://`` broker URLs."""
    for scheme in ("redis", "rediss"):
        TRANSPORT_ALIASES[scheme] = "workers.redis_transport:Transport"
