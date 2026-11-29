"""
tests/unit/test_student_deck_routes.py — the Phase 3 endpoints.

  POST   /api/v1/student/sources/<id>/generate
  GET    /api/v1/student/sources/<id>/deck
  PUT    /api/v1/student/cards/<id>
  DELETE /api/v1/student/cards/<id>
  DELETE /api/v1/student/exercises/<id>
"""

from unittest.mock import MagicMock, patch

import pytest

import config

AUTH = {"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}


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
def task():
    with patch("workers.student_tasks.generate_source") as t:
        yield t


class TestStartGeneration:
    def test_unknown_source_is_404(self, client, student_cursor, cursor, task):
        cursor.fetchone.return_value = None
        assert client.post("/api/v1/student/sources/x/generate", headers=AUTH).status_code == 404

    def test_generating_before_reading_the_pages_is_409(self, client, student_cursor, cursor, task):
        cursor.fetchone.side_effect = [("uploaded",), (0,)]
        resp = client.post("/api/v1/student/sources/s-1/generate", headers=AUTH)
        assert resp.status_code == 409

    def test_queues_a_job_and_returns_202(self, client, student_cursor, cursor, task):
        cursor.fetchone.side_effect = [("ready",), (5,), ("job-1",)]
        resp = client.post("/api/v1/student/sources/s-1/generate", headers=AUTH)
        assert resp.status_code == 202
        assert resp.get_json()["job_id"] == "job-1"

    def test_a_second_tap_returns_the_job_already_running(
        self, client, student_cursor, cursor, task
    ):
        cursor.fetchone.side_effect = [("generating",), ("job-running", "running", False)]
        resp = client.post("/api/v1/student/sources/s-1/generate", headers=AUTH)
        assert resp.status_code == 202
        assert resp.get_json()["job_id"] == "job-running"

    def test_regenerate_is_passed_through_to_the_worker(
        self, client, student_cursor, cursor, task, monkeypatch
    ):
        monkeypatch.setattr(config, "FEATURE_ASYNC_TASKS", True)
        cursor.fetchone.side_effect = [("ready",), (5,), ("job-2",)]
        resp = client.post(
            "/api/v1/student/sources/s-1/generate", json={"regenerate": True}, headers=AUTH
        )
        assert resp.get_json()["regenerate"] is True
        task.delay.assert_called_once_with("stu-1", "s-1", "job-2", True)

    def test_a_first_run_is_not_a_regeneration(
        self, client, student_cursor, cursor, task, monkeypatch
    ):
        monkeypatch.setattr(config, "FEATURE_ASYNC_TASKS", True)
        cursor.fetchone.side_effect = [("ready",), (5,), ("job-3",)]
        client.post("/api/v1/student/sources/s-1/generate", json={}, headers=AUTH)
        task.delay.assert_called_once_with("stu-1", "s-1", "job-3", False)


class TestDeck:
    def test_unknown_source_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert client.get("/api/v1/student/sources/x/deck", headers=AUTH).status_code == 404

    def test_every_item_carries_its_source_sentence(self, client, student_cursor, cursor):
        """Spec §10 Phase 3: every item shows the sentence it came from."""
        cursor.fetchone.side_effect = [
            ("s-1", "Lecture 4", "ready", 3),
            (
                4,
                1,
                [
                    {
                        "kind": "card",
                        "reason": "quote_not_in_source",
                        "quote": "invented",
                        "detail": "not on your pages",
                    }
                ],
                "done",
                None,
                False,
            ),
        ]
        cursor.fetchall.side_effect = [
            [
                (
                    "c-1",
                    "basic",
                    "Front",
                    "Back",
                    "A real sentence from the page.",
                    "active",
                    False,
                    2,
                )
            ],
            [
                (
                    "e-1",
                    "mcq",
                    "Prompt",
                    ["a", "b"],
                    "a",
                    None,
                    "Because.",
                    "A real sentence from the page.",
                    "active",
                    False,
                    2,
                )
            ],
        ]
        body = client.get("/api/v1/student/sources/s-1/deck", headers=AUTH).get_json()

        assert body["cards"][0]["source_quote"] == "A real sentence from the page."
        assert body["exercises"][0]["source_quote"] == "A real sentence from the page."
        assert body["cards"][0]["page_no"] == 2

    def test_the_student_is_told_how_many_items_were_dropped(self, client, student_cursor, cursor):
        """Adam's call: rejects are reported, not swallowed."""
        cursor.fetchone.side_effect = [
            ("s-1", "Lecture", "ready", 1),
            (
                4,
                3,
                [{"kind": "card", "reason": "quote_not_in_source", "quote": "x", "detail": "y"}],
                "done",
                None,
                False,
            ),
        ]
        cursor.fetchall.side_effect = [[], []]
        body = client.get("/api/v1/student/sources/s-1/deck", headers=AUTH).get_json()
        assert body["generation"]["items_rejected"] == 3
        assert body["generation"]["rejected_samples"][0]["reason"] == "quote_not_in_source"

    def test_a_deck_with_no_generation_yet_is_not_an_error(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("s-1", "Lecture", "ready", 1), None]
        cursor.fetchall.side_effect = [[], []]
        body = client.get("/api/v1/student/sources/s-1/deck", headers=AUTH).get_json()
        assert body["generation"] is None and body["cards"] == []


class TestEditCard:
    def test_unknown_card_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        resp = client.put("/api/v1/student/cards/x", json={"front": "New"}, headers=AUTH)
        assert resp.status_code == 404

    def test_editing_marks_the_card_user_edited(self, client, student_cursor, cursor):
        """user_edited is also what protects the card from the next regeneration."""
        cursor.fetchone.return_value = ("c-1", "basic", "New front", "Back", "active", True)
        resp = client.put("/api/v1/student/cards/c-1", json={"front": "New front"}, headers=AUTH)
        assert resp.status_code == 200
        assert resp.get_json()["user_edited"] is True

    def test_an_empty_front_is_rejected(self, client, student_cursor):
        resp = client.put("/api/v1/student/cards/c-1", json={"front": "  "}, headers=AUTH)
        assert resp.status_code == 400

    def test_an_invalid_status_is_rejected(self, client, student_cursor):
        resp = client.put("/api/v1/student/cards/c-1", json={"status": "banished"}, headers=AUTH)
        assert resp.status_code == 400

    def test_suspending_is_allowed(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("c-1", "basic", "F", "B", "suspended", False)
        resp = client.put("/api/v1/student/cards/c-1", json={"status": "suspended"}, headers=AUTH)
        assert resp.get_json()["status"] == "suspended"

    def test_deleting_is_soft(self, client, student_cursor, cursor):
        """Soft-delete so a regeneration cannot resurrect what the student binned."""
        cursor.fetchone.return_value = ("c-1",)
        resp = client.delete("/api/v1/student/cards/c-1", headers=AUTH)
        assert resp.status_code == 200
        assert "status = 'deleted'" in str(cursor.execute.call_args)

    def test_deleting_an_exercise_is_soft_too(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("e-1",)
        resp = client.delete("/api/v1/student/exercises/e-1", headers=AUTH)
        assert resp.status_code == 200
        assert "status = 'deleted'" in str(cursor.execute.call_args)

    def test_requires_authentication(self, client):
        assert client.delete("/api/v1/student/cards/c-1").status_code in (401, 403)
