"""
Short-answer grading — grounding a mark in the student's own words (§8.6, 4c).

The third application of one idea. Phase 3 grounded a flashcard in the
student's source page. Phase 4b grounded a number in SymPy. This grounds a
*mark* in the student's own answer.

The failure modes of asking a model "is this answer right?" are well known and
all three are invisible in the output:

  * **sycophancy** — a confident wrong answer reads as a right one;
  * **ungroundedness** — the model marks against criteria the rubric never
    had, or against what it wishes the student had written;
  * **inconsistency** — the same answer scores differently on two runs.

So the model is never asked for a score. It is asked, per rubric point:
*is this met, and which words of the student's answer meet it?* Then this
module checks that those words really are in the answer, and computes the
score itself:

    score = (points met AND evidenced) / (points total)

A point the model claims without quotable evidence **does not count**. That
single rule removes all three failure modes at once: a confident wrong answer
has no words to quote, an invented criterion has no rubric point to attach to,
and a count of verified spans is the same on every run.

The trade-off, stated rather than hidden: this biases towards *under*-marking.
A point the student genuinely made in words the model paraphrases instead of
copying is scored as missed. For a study tool that is the right direction to
err — the student sees exactly which point was not found and can judge for
themselves — but it is a real cost, and `ungrounded_claims` is recorded on
every attempt so a prompt that starts paraphrasing shows up as a number rather
than as a quiet drop in marks.

No AI in this module, deliberately — same reason as validate.py. Checking a
model's output with another model call would only move the question.
"""

import logging
import re

from services.student.validate import normalise

logger = logging.getLogger(__name__)

#: Shortest span that can earn a point. Lower than validate.MIN_QUOTE_CHARS
#: (20), because that one guards against a model quoting a fragment of a long
#: page, while this one quotes a student's short answer where "it is positive"
#: is a complete and sufficient piece of evidence.
MIN_EVIDENCE_CHARS = 8

#: An answer shorter than this cannot earn anything and is not worth an AI
#: call. Not a judgement about quality — just about whether there is text.
MIN_ANSWER_CHARS = 3

#: Most rubric points we will grade against. A rubric longer than this is a
#: generation bug, and marking against forty criteria would cost more than the
#: question is worth.
MAX_POINTS = 10

#: Bullet and numbering marks stripped when splitting a prose rubric.
_BULLET = re.compile(r"^\s*(?:[-*•·]|\(?\d+[.)]|[a-z][.)])\s+", re.IGNORECASE)


def parse_points(rubric_points, rubric_text=None):
    """The criteria to mark against, from either storage shape.

    `rubric_points` (JSONB, migration 021) is preferred. `rubric_text` is the
    prose list every exercise generated before Phase 4c has, and is split here
    rather than migrated: a one-off data migration would have to guess at the
    split for rows it cannot see, and guessing wrong would silently change
    what a student is marked against.
    """
    points = []

    if isinstance(rubric_points, list):
        points = [str(p).strip() for p in rubric_points if str(p or "").strip()]

    if not points and rubric_text:
        for line in str(rubric_text).replace(";", "\n").splitlines():
            cleaned = _BULLET.sub("", line).strip()
            if cleaned:
                points.append(cleaned)

    # A rubric that collapsed to one long sentence is still one criterion.
    return points[:MAX_POINTS]


def evidence_is_grounded(evidence, answer):
    """True when *evidence* really is a span of *answer*.

    Same contract as validate.quote_is_grounded and the same normalisation:
    whitespace and smart punctuation fold, **words never do**. A model that
    paraphrases the student has not found evidence, it has written some.
    """
    span = normalise(evidence).casefold()
    if len(span) < MIN_EVIDENCE_CHARS:
        return False
    return span in normalise(answer).casefold()


def score_without_ai(answer):
    """The deterministic pre-pass. Returns a result, or None to ask the model.

    Only one case is genuinely decidable in code: there is no answer. That is
    worth its own path because it is both common (a student taps submit on an
    empty box) and free, and because sending an empty string to be marked
    would spend money to be told it earns nothing.

    Detecting a pasted-back rubric was considered and left out. A student who
    answers in the rubric's own words may well have understood it, and a rule
    that cannot tell those apart would accuse some of them of cheating.
    """
    if not str(answer or "").strip() or len(normalise(answer)) < MIN_ANSWER_CHARS:
        return {
            "score": 0.0,
            "correct": False,
            "graded_by": "code",
            "feedback": "Nothing was submitted, so there was nothing to mark.",
            "criteria": [],
            "ungrounded_claims": 0,
            "pending": False,
        }
    return None


def apply_claims(points, answer, claims):
    """Turn the model's per-point claims into a score computed here.

    `claims` is what the model returned: a list of
    ``{"point_index": int, "met": bool, "evidence": str, "note": str}``.
    Nothing in it is trusted except as an assertion to be checked.

    Returns the full grading result. `criteria` carries one entry per rubric
    point — including the points the model said nothing about, which count as
    not met rather than disappearing from the denominator.
    """
    by_index = {}
    for claim in claims or []:
        if not isinstance(claim, dict):
            continue
        try:
            index = int(claim.get("point_index"))
        except (TypeError, ValueError):
            continue
        if 0 <= index < len(points):
            # A model that claims the same point twice gets its first word on
            # it, not its most generous one.
            by_index.setdefault(index, claim)

    criteria = []
    met_count = 0
    ungrounded = 0

    for index, point in enumerate(points):
        claim = by_index.get(index) or {}
        claimed = bool(claim.get("met"))
        evidence = str(claim.get("evidence") or "").strip()
        grounded = claimed and evidence_is_grounded(evidence, answer)

        if claimed and not grounded:
            ungrounded += 1

        if grounded:
            met_count += 1

        criteria.append(
            {
                "point": point,
                "met": grounded,
                "evidence": evidence if grounded else None,
                # Kept separate from `met` so the UI can say "we could not
                # find where you said this" rather than a flat "missed",
                # which would be a different and less honest claim.
                "claimed_without_evidence": claimed and not grounded,
                "note": str(claim.get("note") or "").strip() or None,
            }
        )

    total = len(points)
    score = (met_count / total) if total else None

    if ungrounded:
        logger.warning(
            "Rubric grading: %d of %d claimed points had no quotable evidence",
            ungrounded,
            total,
        )

    return {
        "score": round(score, 3) if score is not None else None,
        # "Correct" for a partially-credited answer is a judgement the data
        # does not support, so it is only ever True for full marks and False
        # otherwise. The score is what the student is shown.
        "correct": bool(total) and met_count == total,
        "graded_by": "ai",
        "feedback": summarise(met_count, total, criteria),
        "criteria": criteria,
        "ungrounded_claims": ungrounded,
        "pending": False,
    }


def summarise(met_count, total, criteria):
    """One line a student reads before they read the detail."""
    if not total:
        return "This question has no marking points, so it could not be marked."
    if met_count == total:
        return f"All {total} points covered."

    missed = [c["point"] for c in criteria if not c["met"]]
    lead = f"{met_count} of {total} points covered."
    if len(missed) == 1:
        return f"{lead} Missing: {missed[0]}"
    return f"{lead} Missing {len(missed)} points — see below."


def ungraded_reason(points):
    """Why an attempt could not be marked at all, or None if it can be."""
    if not points:
        return "This question was generated without marking points, so it cannot be marked."
    return None
