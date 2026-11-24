"""
tests/unit/test_student_scheduling.py — spaced repetition (spec §6, §12).

Two invariants are named in the spec's required tests and are the ones that
matter if they ever invert:

  * **Again brings a card back sooner than Good.** If that flips, the app is
    teaching backwards — the cards you fail get postponed and the ones you know
    come round again.
  * **Due dates never move backwards.** A review that leaves a card more
    overdue than it was puts it straight back in the queue and loops.

Both are asserted against FSRS *and* against the SM-2 fallback, because the
fallback is the path that runs on a day the library is unavailable and is
therefore the one least likely to be noticed if it is wrong.
"""

import datetime

import pytest

from services.student import scheduling

NOW = datetime.datetime(2026, 11, 24, 12, 0, 0)


def _minutes(state, rating, now=NOW):
    return (scheduling.review(state, rating, now).due_at - now).total_seconds() / 60


def _new():
    return scheduling.CardState()


def _learning():
    return scheduling.CardState(
        due_at=NOW,
        stability=2.3,
        difficulty=5.0,
        reps=1,
        state="learning",
        step=1,
        last_reviewed_at=NOW,
    )


def _mature():
    return scheduling.CardState(
        due_at=NOW,
        stability=30.0,
        difficulty=5.0,
        reps=9,
        lapses=1,
        state="review",
        last_reviewed_at=NOW - datetime.timedelta(days=30),
    )


ALL_STATES = pytest.mark.parametrize(
    "make_state", [_new, _learning, _mature], ids=["new", "learning", "mature"]
)


class TestAgainComesBackSoonerThanGood:
    @ALL_STATES
    def test_with_fsrs(self, make_state):
        state = make_state()
        assert _minutes(state, scheduling.AGAIN) < _minutes(state, scheduling.GOOD)

    @ALL_STATES
    def test_with_the_sm2_fallback(self, make_state, monkeypatch):
        monkeypatch.setattr(scheduling, "_fsrs_available", lambda: False)
        state = make_state()
        assert _minutes(state, scheduling.AGAIN) < _minutes(state, scheduling.GOOD)

    @ALL_STATES
    def test_easy_is_not_sooner_than_good(self, make_state):
        state = make_state()
        assert _minutes(state, scheduling.EASY) >= _minutes(state, scheduling.GOOD)


class TestDueDatesNeverMoveBackwards:
    @ALL_STATES
    @pytest.mark.parametrize("rating", scheduling.RATINGS)
    def test_with_fsrs(self, make_state, rating):
        assert scheduling.review(make_state(), rating, NOW).due_at >= NOW

    @ALL_STATES
    @pytest.mark.parametrize("rating", scheduling.RATINGS)
    def test_with_the_sm2_fallback(self, make_state, rating, monkeypatch):
        monkeypatch.setattr(scheduling, "_fsrs_available", lambda: False)
        assert scheduling.review(make_state(), rating, NOW).due_at >= NOW

    def test_a_long_overdue_card_is_not_scheduled_into_the_past(self):
        """The case that would loop: a card overdue by a month."""
        overdue = scheduling.CardState(
            due_at=NOW - datetime.timedelta(days=30),
            stability=5.0,
            difficulty=5.0,
            reps=3,
            state="review",
            last_reviewed_at=NOW - datetime.timedelta(days=35),
        )
        for rating in scheduling.RATINGS:
            assert scheduling.review(overdue, rating, NOW).due_at >= NOW

    def test_a_scheduler_returning_the_past_is_clamped(self, monkeypatch):
        """Belt and braces: even a misbehaving scheduler cannot cause the loop."""

        def past(state, rating, now):
            return scheduling.CardState(due_at=now - datetime.timedelta(days=1))

        monkeypatch.setattr(scheduling, "_review_with_fsrs", past)
        assert scheduling.review(_new(), scheduling.GOOD, NOW).due_at > NOW


class TestFallback:
    def test_an_unavailable_library_still_schedules(self, monkeypatch):
        monkeypatch.setattr(scheduling, "_fsrs_available", lambda: False)
        result = scheduling.review(_new(), scheduling.GOOD, NOW)
        assert result.due_at > NOW and result.state == "review"

    def test_a_library_that_raises_still_schedules(self, monkeypatch):
        """A broken scheduler must not cost the student their review."""

        def boom(*_a, **_k):
            raise RuntimeError("fsrs exploded")

        monkeypatch.setattr(scheduling, "_review_with_fsrs", boom)
        result = scheduling.review(_new(), scheduling.GOOD, NOW)
        assert result.due_at > NOW

    def test_sm2_never_drops_ease_below_its_floor(self, monkeypatch):
        monkeypatch.setattr(scheduling, "_fsrs_available", lambda: False)
        state = scheduling.CardState(difficulty=1.3, stability=10, reps=5, state="review")
        for _ in range(10):
            state = scheduling.review(state, scheduling.AGAIN, NOW)
        assert state.difficulty >= scheduling._SM2_MIN_EASE


class TestBookkeeping:
    def test_reps_increment_on_every_review(self):
        assert scheduling.review(scheduling.CardState(reps=4), scheduling.GOOD, NOW).reps == 5

    def test_lapses_increment_only_on_again(self):
        start = scheduling.CardState(reps=4, lapses=1)
        assert scheduling.review(start, scheduling.AGAIN, NOW).lapses == 2
        assert scheduling.review(start, scheduling.GOOD, NOW).lapses == 1

    def test_last_reviewed_at_is_recorded(self):
        assert scheduling.review(_new(), scheduling.GOOD, NOW).last_reviewed_at is not None

    def test_the_state_is_one_the_schema_allows(self):
        """migration 016 has a CHECK; an unmapped state would fail the insert."""
        allowed = {"new", "learning", "review", "relearning"}
        for make in (_new, _learning, _mature):
            for rating in scheduling.RATINGS:
                assert scheduling.review(make(), rating, NOW).state in allowed

    @pytest.mark.parametrize("bad", [0, 5, -1, None, "good", 2.5])
    def test_an_invalid_rating_is_refused(self, bad):
        with pytest.raises(ValueError):
            scheduling.review(_new(), bad, NOW)

    def test_as_row_covers_every_persisted_column(self):
        row = scheduling.review(_new(), scheduling.GOOD, NOW).as_row()
        assert set(row) == {
            "due_at",
            "stability",
            "difficulty",
            "reps",
            "lapses",
            "state",
            "step",
            "last_reviewed_at",
        }


class TestButtonPreviews:
    def test_every_button_gets_an_interval(self):
        previews = scheduling.interval_minutes(_new(), now=NOW)
        assert set(previews) == {"again", "hard", "good", "easy"}
        assert all(isinstance(v, int) and v >= 0 for v in previews.values())

    def test_the_previews_are_ordered_the_way_the_buttons_are(self):
        previews = scheduling.interval_minutes(_mature(), now=NOW)
        assert previews["again"] < previews["good"] <= previews["easy"]
