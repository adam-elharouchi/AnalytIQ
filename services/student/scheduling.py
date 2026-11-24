"""
Spaced repetition (spec §6, §8 "rules decide, AI handles language").

This is the clearest case of the principle the whole product is built on: when
a card comes back is decided by an algorithm, not by a model. No AI call
appears anywhere in this file.

FSRS is the scheduler, via the ``fsrs`` package. The spec names SM-2 as the
fallback "if it causes trouble", and it is implemented here rather than
promised: if the library is missing or raises, scheduling degrades to SM-2 and
the student still gets a review tomorrow. A broken scheduler must not mean a
broken app.

Two invariants hold whichever path runs, and both are tested (spec §12):

  * **Again brings a card back sooner than Good.** If that inverts, the app is
    teaching the student backwards.
  * **A due date never moves backwards.** Reviewing a card must not make it
    overdue; that would put it straight back in today's queue and loop.

Times are naive UTC throughout, matching every other timestamp in this schema.
FSRS wants aware datetimes, so conversion happens at this boundary and nowhere
else.
"""

import datetime
import logging

logger = logging.getLogger(__name__)

#: The four buttons (spec §4). Values match FSRS's Rating enum.
AGAIN, HARD, GOOD, EASY = 1, 2, 3, 4
RATINGS = (AGAIN, HARD, GOOD, EASY)

#: Maps FSRS's integer state onto the strings migration 016's CHECK allows.
_FSRS_STATE = {1: "learning", 2: "review", 3: "relearning"}

#: SM-2 fallback intervals, in days, for a card that has graduated.
_SM2_MIN_EASE = 1.3
_SM2_FIRST_INTERVAL = 1
_SM2_SECOND_INTERVAL = 6


def _utcnow():
    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def _aware(dt):
    return dt.replace(tzinfo=datetime.timezone.utc) if dt and dt.tzinfo is None else dt


def _naive(dt):
    if dt is None:
        return None
    return dt.astimezone(datetime.timezone.utc).replace(tzinfo=None) if dt.tzinfo else dt


class CardState:
    """One card's schedule, in the shape student_card_state stores.

    Deliberately a plain object rather than the library's Card: this is what
    crosses the boundary between the database and whichever scheduler runs, so
    it must not depend on the library being importable.
    """

    __slots__ = (
        "due_at",
        "stability",
        "difficulty",
        "reps",
        "lapses",
        "state",
        "step",
        "last_reviewed_at",
    )

    def __init__(
        self,
        due_at=None,
        stability=None,
        difficulty=None,
        reps=0,
        lapses=0,
        state="new",
        step=None,
        last_reviewed_at=None,
    ):
        self.due_at = due_at
        self.stability = stability
        self.difficulty = difficulty
        self.reps = reps or 0
        self.lapses = lapses or 0
        self.state = state or "new"
        self.step = step
        self.last_reviewed_at = last_reviewed_at

    def as_row(self):
        return {
            "due_at": self.due_at,
            "stability": self.stability,
            "difficulty": self.difficulty,
            "reps": self.reps,
            "lapses": self.lapses,
            "state": self.state,
            "step": self.step,
            "last_reviewed_at": self.last_reviewed_at,
        }

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<CardState {self.state} due={self.due_at} reps={self.reps}>"


def _fsrs_available():
    try:
        import fsrs  # noqa: F401

        return True
    except Exception:  # pragma: no cover - exercised by the fallback test
        return False


def _review_with_fsrs(state, rating, now):
    """Schedule with FSRS. Raises if the library misbehaves; caller falls back."""
    from fsrs import Card, Rating, Scheduler

    card = Card()
    card.state = {"learning": 1, "review": 2, "relearning": 3}.get(state.state, 1)
    card.step = state.step if state.step is not None else 0
    card.stability = state.stability
    card.difficulty = state.difficulty
    card.due = _aware(state.due_at) or _aware(now)
    card.last_review = _aware(state.last_reviewed_at)

    updated, _log = Scheduler().review_card(card, Rating(rating), _aware(now))

    return CardState(
        due_at=_naive(updated.due),
        stability=updated.stability,
        difficulty=updated.difficulty,
        reps=state.reps + 1,
        lapses=state.lapses + (1 if rating == AGAIN else 0),
        state=_FSRS_STATE.get(int(updated.state), "review"),
        step=updated.step,
        last_reviewed_at=_naive(updated.last_review) or now,
    )


def _review_with_sm2(state, rating, now):
    """The spec's named fallback. Plain SM-2, no library.

    Kept deliberately simple: its job is to keep the app working on a day the
    scheduler is unavailable, not to match FSRS.
    """
    ease = state.difficulty if state.difficulty and state.difficulty >= _SM2_MIN_EASE else 2.5
    reps = state.reps + 1
    lapses = state.lapses

    if rating == AGAIN:
        lapses += 1
        ease = max(_SM2_MIN_EASE, ease - 0.20)
        interval_minutes = 1  # straight back into the session
        new_state = "relearning"
    else:
        if rating == HARD:
            ease = max(_SM2_MIN_EASE, ease - 0.15)
        elif rating == EASY:
            ease += 0.15

        previous_days = (state.stability or 0) or 0
        if previous_days <= 0:
            days = _SM2_FIRST_INTERVAL
        elif previous_days < _SM2_SECOND_INTERVAL:
            days = _SM2_SECOND_INTERVAL
        else:
            days = previous_days * ease
        if rating == HARD:
            days = max(_SM2_FIRST_INTERVAL, days * 0.6)
        interval_minutes = int(days * 24 * 60)
        new_state = "review"

    return CardState(
        due_at=now + datetime.timedelta(minutes=interval_minutes),
        stability=interval_minutes / (24 * 60),
        difficulty=ease,
        reps=reps,
        lapses=lapses,
        state=new_state,
        step=None,
        last_reviewed_at=now,
    )


def review(state, rating, now=None):
    """Schedule a card after the student rates it. Returns a new CardState.

    Args:
        state: the card's current CardState.
        rating: AGAIN, HARD, GOOD or EASY.
        now: review time, naive UTC. Defaults to now.

    Falls back to SM-2 if FSRS is unavailable or raises, because a scheduler
    that errors must not cost the student their review.
    """
    if rating not in RATINGS:
        raise ValueError(f"rating must be one of {RATINGS}, got {rating!r}")
    now = now or _utcnow()
    state = state or CardState()

    if _fsrs_available():
        try:
            new_state = _review_with_fsrs(state, rating, now)
        except Exception:
            logger.warning("FSRS failed; falling back to SM-2 for this review", exc_info=True)
            new_state = _review_with_sm2(state, rating, now)
    else:
        logger.warning("fsrs is not installed; scheduling with SM-2")
        new_state = _review_with_sm2(state, rating, now)

    # A review must never make a card more overdue than it already was: that
    # would put it straight back into today's queue and loop forever.
    if new_state.due_at is None or new_state.due_at < now:
        logger.error("Scheduler returned a due date in the past; clamping to now")
        new_state.due_at = now + datetime.timedelta(minutes=1)

    return new_state


def interval_minutes(state, now=None):
    """How far ahead each button would push this card. For the review UI.

    Shown on the buttons so the student can see what they are choosing, the
    way every other spaced-repetition app does.
    """
    now = now or _utcnow()
    out = {}
    for name, value in (("again", AGAIN), ("hard", HARD), ("good", GOOD), ("easy", EASY)):
        scheduled = review(state, value, now)
        out[name] = max(0, int((scheduled.due_at - now).total_seconds() // 60))
    return out
