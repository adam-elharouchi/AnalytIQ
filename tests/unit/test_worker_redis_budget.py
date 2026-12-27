"""
tests/unit/test_worker_redis_budget.py — the worker lives within a free Redis
plan, and survives running out of it (D-075).

Production's worker went down on 2026-12-11. Idle, it asked Redis for work
every second and used the plan's 500,000 monthly requests in days. Redis then
refused everything, the worker exited, Render restarted it into the same
refusal, and after a day of that suspended it.
"""

import logging
import os
import signal
import socketserver
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from celery.worker.consumer import Consumer as CeleryConsumer
from kombu import Connection
from kombu.transport import redis as kombu_redis
from redis.exceptions import ResponseError

import config
from workers import consumer as worker_consumer
from workers import redis_transport
from workers.celery_app import celery_app

REPO = Path(__file__).resolve().parents[2]
#: Upstash's words, from the production logs.
QUOTA_MESSAGE = "max requests limit exceeded. Limit: 500000, Usage: 500000."
MONTHLY_LIMIT = 500_000
SECONDS_PER_MONTH = 31 * 24 * 3600


# ── asking less ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("url", ["redis://localhost:1/0", "rediss://localhost:1/0"])
def test_the_broker_connection_uses_our_transport(url):
    """Production's URL is rediss://, so both schemes matter."""
    assert Connection(url).get_transport_cls() is redis_transport.Transport


def _brpop_wait_sent_to_redis():
    """Run the real kombu code and read the wait off the command it sends."""
    channel_cls = Connection(config.REDIS_URL).get_transport_cls().Channel
    channel = object.__new__(channel_cls)
    channel.__dict__.update(
        _active_queues=["celery"],
        active_fanout_queues=set(),
        _queue_cycle=MagicMock(consume=lambda n: ["celery"]),
        client=MagicMock(),
        connection=None,  # read by Channel.__del__
    )
    channel._brpop_start()
    command = channel.client.connection.send_command.call_args.args
    assert command[0] == "BRPOP"
    return command[-1]


def test_an_idle_month_fits_well_inside_the_free_plan():
    wait = _brpop_wait_sent_to_redis()
    restore_cls = Connection(config.REDIS_URL).get_transport_cls().Channel.QoS
    ticks = restore_cls.restore_visible.__defaults__[-1]

    polls = SECONDS_PER_MONTH / wait
    restores = SECONDS_PER_MONTH / (ticks * 10) * 5  # five requests each, every 10s tick
    # Under half: the site, staging and the jobs themselves share the allowance.
    assert polls + restores < MONTHLY_LIMIT / 2


def test_an_idle_worker_can_still_stop_before_render_kills_it():
    """It finishes its current wait first, and Render allows 30 seconds."""
    assert _brpop_wait_sent_to_redis() <= 25


def test_kombu_still_has_the_methods_we_override():
    """A kombu upgrade that renames these would silently undo the fix."""
    assert kombu_redis.Channel._brpop_start.__defaults__ == (1,)
    assert kombu_redis.QoS.restore_visible.__defaults__ == (0, 10, 10)


def test_the_worker_does_not_send_messages_to_workers_that_do_not_exist(monkeypatch):
    seen = {}
    monkeypatch.setattr(CeleryConsumer, "__init__", lambda self, *a, **kw: seen.update(kw))
    worker_consumer.Consumer(worker_options={"without_gossip": False, "other": 1})
    assert seen["worker_options"] == {
        "without_gossip": True,
        "without_mingle": True,
        "without_heartbeat": True,
        "other": 1,
    }


def test_the_app_is_configured_to_use_our_consumer():
    from kombu.utils.imports import symbol_by_name

    assert symbol_by_name(celery_app.conf.worker_consumer) is worker_consumer.Consumer


# ── running out ──────────────────────────────────────────────────────────────


@pytest.fixture
def patient(monkeypatch):
    """A consumer whose Celery half is replaced by a scripted start()."""
    c = object.__new__(worker_consumer.Consumer)
    c._quota_reported = False
    c.connection = MagicMock()
    c.blueprint = MagicMock()
    c.on_close = MagicMock()
    c.waits = []
    monkeypatch.setattr(worker_consumer.Consumer, "_wait", lambda self, s: self.waits.append(s))

    def script(*outcomes):
        steps = iter(outcomes)

        def start(self):
            outcome = next(steps)
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(CeleryConsumer, "start", start)

    c.script = script
    return c


def test_it_waits_and_picks_up_again_when_requests_return(patient):
    patient.script(ResponseError(QUOTA_MESSAGE), ResponseError(QUOTA_MESSAGE), "ran")
    assert patient.start() == "ran"
    assert patient.waits == [config.REDIS_QUOTA_RETRY_SECONDS] * 2
    assert patient.blueprint.restart.call_count == 2


def test_any_other_redis_error_still_stops_the_worker(patient):
    patient.script(ResponseError("WRONGTYPE Operation against a key"))
    with pytest.raises(ResponseError, match="WRONGTYPE"):
        patient.start()
    assert patient.waits == []


def test_one_outage_is_one_alert(patient, caplog):
    """ERROR is what becomes a Sentry event."""
    patient.script(*[ResponseError(QUOTA_MESSAGE)] * 3, "ran")
    with caplog.at_level(logging.WARNING, logger="workers.consumer"):
        patient.start()
    assert [r.levelname for r in caplog.records] == ["ERROR", "WARNING", "WARNING"]


def test_a_later_outage_alerts_again(patient, caplog, monkeypatch):
    # began, failed; began, failed a day later; began
    clock = iter([0, 1, 1000, 90_000, 90_001])
    monkeypatch.setattr(worker_consumer.time, "monotonic", lambda: next(clock))
    patient.script(ResponseError(QUOTA_MESSAGE), ResponseError(QUOTA_MESSAGE), "ran")
    with caplog.at_level(logging.WARNING, logger="workers.consumer"):
        patient.start()
    assert [r.levelname for r in caplog.records] == ["ERROR", "ERROR"]


class _OutOfRequests(socketserver.StreamRequestHandler):
    """A Redis that answers what Upstash does not bill and refuses the rest."""

    INFO = b"redis_version:7.0.0\r\n"
    FREE = {
        b"PING": b"+PONG\r\n",
        b"INFO": b"$%d\r\n%s\r\n" % (len(INFO), INFO),
        b"SELECT": b"+OK\r\n",
        b"CLIENT": b"+OK\r\n",
    }

    def handle(self):
        while True:
            header = self.rfile.readline()
            if not header:
                return
            args = []
            for _ in range(int(header[1:])):
                size = int(self.rfile.readline()[1:])
                args.append(self.rfile.read(size + 2)[:-2])
            reply = self.FREE.get(args[0].upper())
            if reply is None:
                self.server.refused.append(args[0])
                reply = b"-ERR " + QUOTA_MESSAGE.encode() + b"\r\n"
            self.wfile.write(reply)


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def test_the_real_worker_outlives_a_redis_that_refuses_everything(tmp_path):
    """The production crash, end to end: before the fix this exits with 1."""
    server = _Server(("127.0.0.1", 0), _OutOfRequests)
    server.refused = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    log = tmp_path / "worker.log"
    env = dict(
        os.environ,
        REDIS_URL=f"redis://127.0.0.1:{server.server_address[1]}/0",
        REDIS_QUOTA_RETRY_SECONDS="2",
        FLASK_ENV="testing",
        SENTRY_DSN="",
    )
    command = [sys.executable, "-m", "celery", "-A", "workers.celery_app.celery_app"]
    command += ["worker", "--loglevel=info", "--concurrency=1"]
    with log.open("w") as out:
        worker = subprocess.Popen(command, cwd=REPO, env=env, stdout=out, stderr=out)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and worker.poll() is None:
            if log.read_text().count("Redis has no requests left") >= 2:
                break
            time.sleep(0.25)
        text = log.read_text()
        assert worker.poll() is None, f"the worker exited with {worker.returncode}:\n{text}"
        assert text.count("Redis has no requests left") >= 2, text
        assert server.refused

        worker.send_signal(signal.SIGTERM)
        assert worker.wait(timeout=25) == 0, log.read_text()
    finally:
        if worker.poll() is None:
            worker.kill()
            worker.wait()
        server.shutdown()
        server.server_close()


# ── telling someone ──────────────────────────────────────────────────────────


def test_the_worker_turns_sentry_on_without_students_work(monkeypatch):
    from celery.signals import celeryd_init

    calls = []
    # The whole module, not an attribute of it: test_sentry_config.py reloads
    # core.sentry, so the one imported here may not be the one the worker gets.
    stub = types.ModuleType("core.sentry")
    stub.init_sentry = lambda *a, **kw: calls.append(kw)
    monkeypatch.setitem(sys.modules, "core.sentry", stub)
    celeryd_init.send(sender="test", instance=None, conf=celery_app.conf, options={})
    assert len(calls) == 1
    assert calls[0]["include_local_variables"] is False
