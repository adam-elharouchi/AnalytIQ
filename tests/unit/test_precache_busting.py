"""
tests/unit/test_precache_busting.py — a precached asset can always be replaced.

sw.js serves static assets cache-first, and says why in its own comment:
"because they are versioned by query string". That makes the query string load
bearing. `caches.match` is called without `ignoreSearch`, so the cache key is
the full URL — a file referenced without a `?v=` token gets one permanent key,
is stored under it on the first visit, and is then served from the cache for
as long as the cache name stays the same. Editing the file changes nothing for
anyone who already has it.

That is not hypothetical. #65 changed static/js/api-helper.js without touching
the token, so every returning visitor kept running the previous copy, and two
templates were loading the same file with no token at all — a URL that could
never be busted by any token bump.

These tests do not check which version is current. They check that the
mechanism for changing it exists wherever it is needed.
"""

import glob
import os
import re

SW = "static/sw.js"


def _sw_source():
    return open(SW, encoding="utf-8").read()


def _precached_scripts():
    """The /static/js/* files sw.js puts in the precache list."""
    return set(re.findall(r"'(/static/js/[^']+\.js)'", _sw_source()))


def _templates():
    return glob.glob("templates/**/*.html", recursive=True)


def test_the_precache_list_was_actually_found():
    """A regex that matched nothing would make the tests below vacuous."""
    assert len(_precached_scripts()) >= 3, _precached_scripts()


def test_every_precached_script_is_referenced_with_a_version_token():
    """A precached file loaded from a bare URL can never be replaced.

    The cache key is the whole URL, so /static/js/api-helper.js with no query
    has exactly one key for all time. Cache-first then pins the first copy a
    visitor ever received.
    """
    precached = _precached_scripts()
    offenders = []
    for path in _templates():
        html = open(path, encoding="utf-8").read()
        for m in re.finditer(r'src="(/static/js/[^"?]+\.js)(\?[^"]*)?"', html):
            script, query = m.group(1), m.group(2)
            if script in precached and (not query or "v=" not in query):
                offenders.append(f"{path} -> {script}")
    assert not offenders, (
        "these precached scripts are loaded without a ?v= token, so the "
        "service worker will serve a stale copy forever: " + ", ".join(offenders)
    )


def test_the_cache_name_carries_a_version_that_can_be_changed():
    """Bumping VERSION is the blunt instrument that drops everything stale."""
    src = _sw_source()
    assert re.search(r"var VERSION = '[^']+'", src)
    assert "CACHE = 'analytiq-shell-' + VERSION" in src


def test_old_caches_are_dropped_when_the_version_changes():
    """Otherwise bumping VERSION would leave the stale cache sitting there."""
    src = _sw_source()
    assert "caches.delete" in src
    assert re.search(r"name === CACHE \? null : caches\.delete\(name\)", src)


def test_a_new_worker_takes_over_without_closing_every_tab():
    """skipWaiting + clients.claim are what make a VERSION bump land promptly.

    Without them the new worker waits for every client to close, so a cache
    fix would reach people days after it shipped.
    """
    src = _sw_source()
    assert "skipWaiting()" in src
    assert "clients.claim()" in src


def test_the_worker_itself_is_not_cached_by_the_browser():
    """A cached worker cannot be replaced, which freezes every rule above."""
    from core import factory  # noqa: F401  (import guard: route module loads)

    src = open("core/factory.py", encoding="utf-8").read()
    assert "no-store" in src, "sw.js must be served no-store"
