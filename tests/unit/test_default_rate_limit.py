"""
tests/unit/test_default_rate_limit.py — the default limit fits a real student (D-055).

Every route without its own limit shares the default. In production it was
50 requests an hour, which one student using the app normally goes over:
solve polls every 1.5 s for up to 80 polls, the scan screen every 2 s, and
each card reviewed is a request. Measured, not read off the config — the
51st request in an hour came back 429.

These build the app in a separate process. They have to: the rest of the
suite imports ``config`` before anything sets FLASK_ENV, so it runs on
development's generous numbers (2,000/hour), and no test in the suite had
ever exercised the production default. A fresh process with
FLASK_ENV=testing gets what production gets.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]

_SCENARIO = r"""
import json, os
from app import create_app
import config
from core.extensions import limiter

app = create_app()
limiter.enabled = True
c = app.test_client()

def run(requests):
    limiter.reset()
    codes = [c.get(path, headers=headers).status_code for path, headers in requests]
    return codes.index(429) if 429 in codes else None

me = {"Authorization": "Bearer not-a-real-token", "CF-Connecting-IP": "10.9.9.9"}
evening = (
    [("/api/v1/student/sources/s1/solve/status", me)] * 80
    + [("/api/v1/student/home", me)] * 20
    + [("/api/v1/student/review/queue", me)] * 100
)
room = [("/", {"CF-Connecting-IP": "10.2.2.2"})] * (15 * 30)
limit = config.RATE_LIMIT_DEFAULT_PER_HOUR
runaway = [("/api/v1/student/home", me)] * (limit + 1)

print(json.dumps({
    "debug": config.DEBUG,
    "per_hour": limit,
    "per_day": config.RATE_LIMIT_DEFAULT_PER_DAY,
    "evening_refused_at": run(evening),
    "room_refused_at": run(room),
    "runaway_refused_at": run(runaway),
}))
"""


@pytest.fixture(scope="module")
def production_numbers():
    env = {
        k: v for k, v in os.environ.items() if not k.startswith("RATE_LIMIT_")
    }  # a stray override would test the override, not the default
    env.update(
        FLASK_ENV="testing",
        REDIS_URL="memory://",  # limiter storage in-process; no Redis needed
        FEATURE_ASYNC_TASKS="False",
        FEATURE_CACHING="False",
    )
    env.setdefault("DATABASE_URL", "postgresql://nobody@127.0.0.1:1/none?connect_timeout=1")
    out = subprocess.run(
        [sys.executable, "-c", _SCENARIO],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_this_is_the_production_configuration(production_numbers):
    """If this ran on development's numbers the tests below would prove nothing."""
    assert production_numbers["debug"] is False


def test_one_solve_plus_a_review_session_fits_in_an_hour(production_numbers):
    """80 solve polls, 20 home screens and a 100-card review: one evening."""
    assert production_numbers["evening_refused_at"] is None


def test_a_classroom_loading_pages_from_one_network(production_numbers):
    """A page load carries no token, so it is counted per IP: fifteen
    students on campus Wi-Fi opening a page thirty times each in an hour."""
    assert production_numbers["room_refused_at"] is None


def test_there_is_still_a_ceiling(production_numbers):
    """Generous is not unlimited: a runaway client loop is still stopped,
    and exactly at the configured number."""
    assert production_numbers["runaway_refused_at"] == production_numbers["per_hour"]


def test_a_day_allows_more_than_an_hour(production_numbers):
    assert production_numbers["per_day"] > production_numbers["per_hour"]
