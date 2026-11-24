"""
Grading practice answers (spec §8.6).

The carried-over principle from the professor product, which Phase 0 found and
recommended keeping: **deterministic scoring first, AI only where code cannot
decide, and record which one did it.** Multiple choice and numeric answers are
decided here, in code, with no model call and no cost. Only free-text needs a
model, and that is Phase 4c (docs/DECISIONS.md D-011).

``graded_by`` is returned on every result for the same reason the professor
grader records it: when a score is disputed, the first question is whether a
rule or a model produced it.

Numeric answers are the subtle case. A student typing "1,250.50", "$1250.5" or
"1250.50 " means the same number, and refusing those would be marking
formatting rather than finance. Parsing is therefore forgiving about
separators and currency, and strict about the value: within the exercise's
stored tolerance or wrong.
"""

import logging
import math
import re
import unicodedata

logger = logging.getLogger(__name__)

#: Used when an exercise stores no tolerance. Zero would make any float answer
#: wrong on the last decimal place.
DEFAULT_TOLERANCE = 1e-6

_CURRENCY_AND_SEPARATORS = re.compile(r"[,\s  $£€¥]")
_TRAILING_UNITS = re.compile(r"[%a-zA-Z]+\.?$")


def normalise_text(value):
    """Casefold, collapse whitespace, drop surrounding punctuation."""
    if value is None:
        return ""
    text = unicodedata.normalize("NFKC", str(value)).strip()
    text = re.sub(r"\s+", " ", text)
    return text.strip(" . ").casefold()


def parse_number(value):
    """Parse a student's number, or None if it is not one.

    Accepts "1,250.50", "$1250.5", "1250.50%", " 1250.5 ", "1.25e3" and plain
    negatives. Rejects words. The point is to mark the value, not the typing.
    """
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value)

    text = unicodedata.normalize("NFKC", str(value)).strip()
    if not text:
        return None

    # A trailing unit or percent sign is formatting, not a different answer.
    text = _TRAILING_UNITS.sub("", text).strip()
    text = _CURRENCY_AND_SEPARATORS.sub("", text)

    # Parenthesised negatives, as accounting writes them: (1,250) == -1250.
    if text.startswith("(") and text.endswith(")"):
        text = "-" + text[1:-1]

    try:
        number = float(text)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return number


def grade_mcq(answer, correct_answer, options=None):
    """Exact match on the chosen option, after normalisation.

    Normalised rather than raw so a client that round-trips an option through
    HTML — collapsing whitespace, changing a quote — does not mark a right
    answer wrong.
    """
    chosen = normalise_text(answer)
    expected = normalise_text(correct_answer)

    if not chosen:
        return {"score": 0.0, "correct": False, "graded_by": "code", "feedback": "No answer given."}

    # An answer that is not one of the options at all is worth saying out loud:
    # it usually means the client sent something unexpected.
    if options:
        known = {normalise_text(o) for o in options}
        if chosen not in known:
            logger.info("MCQ answer was not one of the stored options")

    correct = chosen == expected
    return {
        "score": 1.0 if correct else 0.0,
        "correct": correct,
        "graded_by": "code",
        "feedback": "Correct." if correct else f"Not quite — the answer is {correct_answer}.",
    }


def grade_numeric(answer, correct_answer, tolerance=None):
    """Correct when |answer - expected| <= tolerance.

    Tolerance is absolute and comes from the exercise, which is what the
    generator was asked to set appropriately for the quantity. A missing or
    negative tolerance falls back to a hair's breadth rather than to zero,
    because exact float equality would fail on arithmetic the student did
    correctly.
    """
    expected = parse_number(correct_answer)
    if expected is None:
        # The exercise itself is broken; do not blame the student for it.
        logger.error("Numeric exercise has a non-numeric correct_answer: %r", correct_answer)
        return {
            "score": 0.0,
            "correct": False,
            "graded_by": "code",
            "feedback": "This question could not be marked. Skip it for now.",
        }

    given = parse_number(answer)
    if given is None:
        return {
            "score": 0.0,
            "correct": False,
            "graded_by": "code",
            "feedback": "That does not look like a number.",
        }

    try:
        tol = abs(float(tolerance))
    except (TypeError, ValueError):
        tol = DEFAULT_TOLERANCE
    if tol == 0:
        tol = DEFAULT_TOLERANCE

    difference = abs(given - expected)
    correct = difference <= tol
    if correct:
        feedback = "Correct."
    elif difference <= tol * 10:
        feedback = f"Close — the answer is {correct_answer}. Check your rounding."
    else:
        feedback = f"Not quite — the answer is {correct_answer}."

    return {
        "score": 1.0 if correct else 0.0,
        "correct": correct,
        "graded_by": "code",
        "feedback": feedback,
    }


def grade_short(exercise, answer):
    """Mark one short answer against its rubric. Returns the grading result.

    The split of responsibility is the point:

        provider.grade_answer   asks the model for per-point claims
        rubric.apply_claims     checks each claimed quote against the
                                student's own answer and computes the score

    Nothing here can produce a mark the second step did not verify. A model
    that returns a `score` has it dropped at the provider boundary; a model
    that claims a point it cannot quote earns nothing for it.

    Raises provider.ProviderUnavailable when every model failed. The caller
    leaves the attempt saved and unmarked rather than scoring it zero — an
    outage is not a wrong answer.
    """
    from services.student import provider, rubric

    decided = rubric.score_without_ai(answer)
    if decided is not None:
        return decided

    points = rubric.parse_points(exercise.get("rubric_points"), exercise.get("rubric"))
    reason = rubric.ungraded_reason(points)
    if reason:
        return {
            "score": None,
            "correct": None,
            "graded_by": None,
            "feedback": reason,
            "criteria": [],
            "ungrounded_claims": 0,
            "pending": True,
        }

    claims, meta = provider.grade_answer(exercise.get("prompt"), points, answer)
    result = rubric.apply_claims(points, answer, claims)
    result["meta"] = meta
    return result


def grade(exercise, answer):
    """Grade one attempt. Returns score, correct, graded_by and feedback.

    ``exercise`` is the stored row as a dict: type, correct_answer, tolerance,
    options, rubric.
    """
    kind = (exercise.get("type") or "").lower()

    if kind == "mcq":
        return grade_mcq(answer, exercise.get("correct_answer"), exercise.get("options"))
    if kind == "numeric":
        return grade_numeric(answer, exercise.get("correct_answer"), exercise.get("tolerance"))
    if kind == "short":
        # Phase 4c. Deterministic first, as D-011 set out: an empty answer is
        # decided here for free. Anything else needs the model's per-point
        # claims, which only grade_short() can fetch — so this returns the
        # pending shape and the caller does the marking. Keeping the AI call
        # out of this function keeps grading.py importable and testable
        # without a provider, which is how the MCQ and numeric paths got to
        # be trustworthy.
        from services.student import rubric

        decided = rubric.score_without_ai(answer)
        if decided is not None:
            return decided

        return {
            "score": None,
            "correct": None,
            "graded_by": None,
            "feedback": "Saved. Marking this one…",
            "pending": True,
            "needs_rubric": True,
        }

    logger.error("Cannot grade exercise of unknown type %r", kind)
    return {
        "score": None,
        "correct": None,
        "graded_by": None,
        "feedback": "This question could not be marked.",
        "pending": True,
    }
