"""
tests/unit/test_student_file_delete.py — removing a student's stored files (D-050).

``storage.delete_student_files`` existed from Phase 1 and was never called, so
it had no tests. Two properties matter once account deletion depends on it:

  nothing is truncated   Supabase's bucket.list returns one page (100) and
                         says nothing about the rest; a student with 101
                         scans used to keep the 101st
  failure is loud        a failure returns -1, which makes the account
                         delete refuse rather than report a clean delete
"""

from unittest.mock import MagicMock, patch

import core.storage as storage


class FakeBucket:
    """Just enough of a Supabase bucket: paged listing, batched removal."""

    def __init__(self, tree):
        self.tree = tree  # prefix -> list of names
        self.removed = []
        self.remove_calls = 0

    def list(self, prefix, options=None):
        options = options or {}
        limit = options.get("limit", 100)
        offset = options.get("offset", 0)
        names = self.tree.get(prefix, [])
        return [{"name": n} for n in names[offset : offset + limit]]

    def remove(self, paths):
        assert len(paths) <= 100, "one remove call took more than a page"
        self.remove_calls += 1
        self.removed.extend(paths)


def _with_bucket(bucket):
    client = MagicMock()
    client.storage.from_.return_value = bucket
    return patch.object(storage, "supabase", client)


def test_every_source_is_reached_past_the_first_page():
    """The bug: one bucket.list call sees 100 sources and stops."""
    root = "students/u1"
    tree = {root: [f"s{i:03d}" for i in range(250)]}
    for i in range(250):
        tree[f"{root}/s{i:03d}"] = ["page-1.jpg"]
    bucket = FakeBucket(tree)

    with _with_bucket(bucket):
        removed = storage.delete_student_files("u1")

    assert removed == 250
    assert len(bucket.removed) == 250
    assert f"{root}/s249/page-1.jpg" in bucket.removed


def test_every_file_inside_a_source_is_reached_past_the_first_page():
    root = "students/u1"
    tree = {root: ["big"], f"{root}/big": [f"p{i}.jpg" for i in range(130)]}
    bucket = FakeBucket(tree)

    with _with_bucket(bucket):
        assert storage.delete_student_files("u1") == 130
    assert bucket.remove_calls == 2


def test_nobody_elses_files_are_touched():
    tree = {
        "students/u1": ["a"],
        "students/u1/a": ["x.jpg"],
        "students/u2": ["b"],
        "students/u2/b": ["y.jpg"],
    }
    bucket = FakeBucket(tree)

    with _with_bucket(bucket):
        storage.delete_student_files("u1")

    assert bucket.removed == ["students/u1/a/x.jpg"]


def test_a_student_with_no_files_is_a_clean_zero():
    with _with_bucket(FakeBucket({})):
        assert storage.delete_student_files("u1") == 0


def test_a_storage_failure_is_reported_not_swallowed():
    bucket = MagicMock()
    bucket.list.side_effect = RuntimeError("supabase is down")
    with _with_bucket(bucket):
        assert storage.delete_student_files("u1") == -1
