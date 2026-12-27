"""
tests/unit/test_student_review_routes.py — the Phase 4 endpoints.

  GET  /api/v1/student/review/queue
  POST /api/v1/student/cards/<id>/review
  GET  /api/v1/student/practice
  POST /api/v1/student/exercises/<id>/attempt
  GET  /api/v1/student/home
"""

import datetime
from unittest.mock import MagicMock, patch

import pytest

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


def _statements(cursor):
    return " ".join(str(c) for c in cursor.execute.call_args_list)


class TestReviewQueue:
    def test_a_never_reviewed_card_is_due_immediately(self, client, student_cursor, cursor):
        """A freshly generated deck enters the rotation with no extra step."""
        cursor.fetchall.return_value = [
            (
                "c-1",
                "basic",
                "Front",
                "Back",
                "A quote.",
                None,
                3,
                None,
                None,
                None,
                0,
                0,
                None,
                None,
                None,
                "Lecture 4",
                "page-3",
            ),
        ]
        cursor.fetchone.return_value = (1,)
        body = client.get("/api/v1/student/review/queue", headers=AUTH).get_json()
        assert len(body["cards"]) == 1 and body["due_total"] == 1
        assert "due_at IS NULL" in _statements(cursor)

    def test_each_card_says_which_source_and_page_it_came_from(
        self, client, student_cursor, cursor
    ):
        """The app titles the card window with these and links to the photo (N3)."""
        cursor.fetchall.return_value = [
            (
                "c-1",
                "basic",
                "F",
                "B",
                "q",
                None,
                3,
                None,
                None,
                None,
                0,
                0,
                None,
                None,
                None,
                "Lecture 4",
                "page-3",
            ),
        ]
        cursor.fetchone.return_value = (1,)
        card = client.get("/api/v1/student/review/queue", headers=AUTH).get_json()["cards"][0]
        assert card["source_title"] == "Lecture 4" and card["source_page_id"] == "page-3"

    def test_each_card_carries_its_button_intervals(self, client, student_cursor, cursor):
        """So the student can see what each rating costs before choosing."""
        cursor.fetchall.return_value = [
            (
                "c-1",
                "basic",
                "F",
                "B",
                "q",
                None,
                1,
                None,
                None,
                None,
                0,
                0,
                None,
                None,
                None,
                None,
                None,
            ),
        ]
        cursor.fetchone.return_value = (1,)
        card = client.get("/api/v1/student/review/queue", headers=AUTH).get_json()["cards"][0]
        assert set(card["intervals"]) == {"again", "hard", "good", "easy"}
        assert card["intervals"]["again"] < card["intervals"]["good"]

    def test_an_empty_queue_is_not_an_error(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = (0,)
        resp = client.get("/api/v1/student/review/queue", headers=AUTH)
        assert resp.status_code == 200 and resp.get_json()["cards"] == []

    def test_the_limit_is_capped(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = (0,)
        client.get("/api/v1/student/review/queue?limit=99999", headers=AUTH)
        assert "200" in _statements(cursor)

    def test_a_nonsense_limit_does_not_500(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = (0,)
        assert client.get("/api/v1/student/review/queue?limit=abc", headers=AUTH).status_code == 200


class TestRateCard:
    @pytest.mark.parametrize("bad", [0, 5, -1, "good", None])
    def test_an_invalid_rating_is_refused(self, client, student_cursor, bad):
        resp = client.post("/api/v1/student/cards/c-1/review", json={"rating": bad}, headers=AUTH)
        assert resp.status_code == 400

    def test_an_unknown_card_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        resp = client.post("/api/v1/student/cards/x/review", json={"rating": 3}, headers=AUTH)
        assert resp.status_code == 404

    def test_a_rating_schedules_the_card_and_logs_the_review(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("c-1",), None]  # card exists, no state yet
        resp = client.post("/api/v1/student/cards/c-1/review", json={"rating": 3}, headers=AUTH)
        assert resp.status_code == 200

        statements = _statements(cursor)
        assert "INSERT INTO student_card_state" in statements
        assert "INSERT INTO student_card_reviews" in statements
        assert resp.get_json()["reps"] == 1

    def test_again_is_scheduled_sooner_than_good(self, client, student_cursor, cursor):
        """The spec §12 invariant, end to end through the endpoint."""
        due = {}
        for rating in (1, 3):
            cursor.fetchone.side_effect = [("c-1",), None]
            body = client.post(
                "/api/v1/student/cards/c-1/review", json={"rating": rating}, headers=AUTH
            ).get_json()
            due[rating] = body["due_at"]
        assert due[1] < due[3]

    def test_an_again_rating_records_a_lapse(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("c-1",), None]
        body = client.post(
            "/api/v1/student/cards/c-1/review", json={"rating": 1}, headers=AUTH
        ).get_json()
        assert body["lapses"] == 1


class TestPractice:
    def test_the_correct_answer_is_not_sent_before_the_student_answers(
        self, client, student_cursor, cursor
    ):
        """Otherwise the answers are readable in devtools."""
        cursor.fetchall.return_value = [
            ("e-1", "mcq", "Prompt?", ["a", "b"], "A quote.", 2, "p-1"),
        ]
        body = client.get("/api/v1/student/practice?source_id=s-1", headers=AUTH).get_json()
        assert "correct_answer" not in body["exercises"][0]
        assert body["exercises"][0]["source_quote"] == "A quote."

    def test_an_empty_practice_set_is_not_an_error(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = []
        assert client.get("/api/v1/student/practice", headers=AUTH).status_code == 200


class TestSubmitAttempt:
    def test_an_answer_is_required(self, client, student_cursor):
        assert (
            client.post("/api/v1/student/exercises/e-1/attempt", json={}, headers=AUTH).status_code
            == 400
        )

    def test_an_unknown_exercise_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        resp = client.post(
            "/api/v1/student/exercises/x/attempt", json={"answer": "a"}, headers=AUTH
        )
        assert resp.status_code == 404

    def test_a_numeric_answer_is_graded_in_code_and_recorded(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("numeric", "42", 0.5, None, None, "Because.", "Q?", None)
        body = client.post(
            "/api/v1/student/exercises/e-1/attempt", json={"answer": "42.2"}, headers=AUTH
        ).get_json()
        assert body["correct"] is True and body["graded_by"] == "code"
        assert "INSERT INTO student_attempts" in _statements(cursor)

    def test_an_answer_outside_tolerance_is_wrong(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("numeric", "42", 0.1, None, None, None, "Q?", None)
        body = client.post(
            "/api/v1/student/exercises/e-1/attempt", json={"answer": "50"}, headers=AUTH
        ).get_json()
        assert body["correct"] is False

    def test_the_correct_answer_is_revealed_only_after_submitting(
        self, client, student_cursor, cursor
    ):
        cursor.fetchone.return_value = ("mcq", "a", None, ["a", "b"], None, "Because.", "Q?", None)
        body = client.post(
            "/api/v1/student/exercises/e-1/attempt", json={"answer": "b"}, headers=AUTH
        ).get_json()
        assert body["correct_answer"] == "a" and body["explanation"] == "Because."

    def test_a_short_answer_is_marked_against_its_rubric(self, client, student_cursor, cursor):
        """Phase 4c replaced "saved unscored" with a real mark.

        This test asserted the old behaviour (score None, graded_by None)
        until 2026-11-24. What it was really protecting is that a student's
        words are never lost, and that still holds — see
        tests/unit/test_student_grading_routes.py for the cases where marking
        cannot happen and the attempt is saved unmarked instead. The marking
        itself is covered in detail there and in test_student_rubric.py.
        """
        from unittest.mock import patch

        cursor.fetchone.side_effect = [
            (
                "short",
                None,
                None,
                None,
                "- Mentions discounting",
                None,
                "Explain NPV.",
                ["Mentions discounting"],
            ),
            ("attempt-1",),
        ]
        with patch("blueprints.student.usage.check_grading_allowance"), patch(
            "blueprints.student.usage.record_grading"
        ), patch(
            "services.student.provider.grade_answer",
            return_value=(
                [{"point_index": 0, "met": True, "evidence": "it discounts cash flows"}],
                {},
            ),
        ):
            body = client.post(
                "/api/v1/student/exercises/e-1/attempt",
                json={"answer": "Well, it discounts cash flows to today."},
                headers=AUTH,
            ).get_json()

        assert body["score"] == 1.0
        assert body["graded_by"] == "ai"
        assert "INSERT INTO student_attempts" in _statements(cursor)


class TestHome:
    TODAY = datetime.date(2026, 12, 26)

    def _home(
        self, client, cursor, days=(), recent=(), due=0, reviewed=0, url="/api/v1/student/home"
    ):
        cursor.fetchone.side_effect = [(due,), (20,), (self.TODAY, reviewed)]
        cursor.fetchall.side_effect = [[(d,) for d in days], list(recent)]
        return client.get(url, headers=AUTH).get_json()

    def _ago(self, n):
        return self.TODAY - datetime.timedelta(days=n)

    def test_reports_what_the_home_screen_needs(self, client, student_cursor, cursor):
        row = ("s-1", "Lecture 4", "ready", 12, "page", "photos", 24, 6, "pg-1")
        body = self._home(client, cursor, recent=[row], due=7, reviewed=3)
        assert body["due_today"] == 7
        assert body["daily_goal"] == 20
        assert body["reviewed_today"] == 3
        assert body["recent_sources"] == [
            {
                "id": "s-1",
                "title": "Lecture 4",
                "status": "ready",
                "page_count": 12,
                "mode": "page",
                "kind": "photos",
                "cards": 24,
                "exercises": 6,
                "thumb_page_id": "pg-1",
            }
        ]

    @pytest.mark.parametrize(
        "ago, streak",
        [
            ([0, 1, 2], 3),  # today and the two days before
            ([1, 2], 2),  # nothing yet today: yesterday's streak still stands
            ([0, 3], 1),  # a gap stops the count
            ([2, 3], 0),  # two days without study ends it
            ([], 0),
        ],
    )
    def test_a_streak_is_counted_from_the_review_log(
        self, client, student_cursor, cursor, ago, streak
    ):
        """Computed, not stored — a stored streak drifts."""
        body = self._home(client, cursor, days=[self._ago(n) for n in ago])
        assert body["streak_days"] == streak

    @pytest.mark.parametrize("tz", ["", "'; DROP TABLE users;--", "x" * 65, "Bad%00Zone"])
    def test_a_malformed_time_zone_never_reaches_the_database(
        self, client, student_cursor, cursor, tz
    ):
        self._home(client, cursor, url=f"/api/v1/student/home?tz={tz}")
        zones = [c.args[1] for c in cursor.execute.call_args_list if "TIME ZONE" in c.args[0]]
        assert zones == [{"tz": "UTC"}, ("UTC",)]

    def test_requires_authentication(self, client):
        assert client.get("/api/v1/student/home").status_code in (401, 403)
