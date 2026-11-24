"""
Source-quote validation — the grounding contract (spec §5.2, §8.4).

AnalytIQ's claim is that a card comes from the student's own page, not from a
model's memory. This module is where that claim is either true or merely
asserted. It is deliberately **pure code with no AI in it**: checking a model's
output with another model call would only move the question.

The check
---------
Every generated item carries ``source_quote``, a sentence the model says it
copied from the chunk. An item is kept only if that quote really is in the
chunk.

Normalisation is narrow on purpose:

* whitespace is collapsed — models reflow line breaks out of PDFs, and a page
  that wrapped mid-sentence is still the same sentence;
* the Unicode punctuation a model substitutes for ASCII is folded back —
  curly quotes, en and em dashes, ellipsis characters;
* **words are never touched.** No stemming, no synonyms, no fuzzy ratio. The
  moment a changed word is tolerated the check stops being grounding and
  becomes decoration, because "close to something on the page" is exactly what
  a confabulation looks like.

Cloze
-----
A cloze card is not validated so much as *constructed*. The model returns only
the quote and the span to hide; the front is built here by blanking that span.
Front and back therefore reconstruct the quote by construction, and a whole
class of invention becomes impossible rather than merely detected. If the span
is not in the quote, there is no card to build.

Rejections are returned, not swallowed: the caller reports the count to the
student and keeps a sample, because a high reject rate is a prompt problem we
want visible rather than a quiet quality drop.
"""

import re
import unicodedata

#: Smart punctuation a model substitutes for the ASCII in the source, mapped
#: back before comparison. Folding these is not a tolerance for different
#: words — the characters carry no meaning the student would notice.
_PUNCT_FOLD = {
    "‘": "'",
    "’": "'",
    "‚": "'",
    "‛": "'",
    "“": '"',
    "”": '"',
    "„": '"',
    "‟": '"',
    "‐": "-",
    "‑": "-",
    "‒": "-",
    "–": "-",
    "—": "-",
    "―": "-",
    "−": "-",
    " ": " ",
    " ": " ",
    " ": " ",
    "…": "...",
}

_WHITESPACE = re.compile(r"\s+")

#: A quote shorter than this proves nothing — "the", "NPV" or "is" appears in
#: almost any page, so a model could ground an invented card on a fragment.
MIN_QUOTE_CHARS = 20

#: Most marking points a short answer may carry. Beyond this the student
#: gets a wall of red for an answer that was mostly right; see the
#: generate_items.v2 prompt, which asks for two to four.
MAX_RUBRIC_POINTS = 6

#: The blank a cloze front shows in place of the hidden span.
CLOZE_BLANK = "……"  # ……


class Rejected:
    """One discarded item and why. Reported to the student, not swallowed."""

    __slots__ = ("kind", "reason", "quote", "detail")

    def __init__(self, kind, reason, quote="", detail=""):
        self.kind = kind  # "card" | "exercise"
        self.reason = reason  # short machine-ish code
        self.quote = (quote or "")[:300]
        self.detail = detail

    def as_dict(self):
        return {
            "kind": self.kind,
            "reason": self.reason,
            "quote": self.quote,
            "detail": self.detail,
        }

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<Rejected {self.kind} {self.reason}: {self.quote[:40]!r}>"


def normalise(text):
    """Fold whitespace and smart punctuation. Never touches words.

    NFKC first so that composed and decomposed accents compare equal — a model
    echoing an accented term should not fail grounding over an encoding detail.
    """
    if not text:
        return ""
    folded = unicodedata.normalize("NFKC", str(text))
    folded = "".join(_PUNCT_FOLD.get(ch, ch) for ch in folded)
    return _WHITESPACE.sub(" ", folded).strip()


def quote_is_grounded(quote, chunk_text):
    """True when *quote* really appears in *chunk_text*.

    Case-sensitive on purpose for the containment test? No — case is folded,
    because a model capitalising the first word of a mid-sentence quote is a
    formatting artefact, not a different claim. Everything else must match.
    """
    q = normalise(quote).casefold()
    if len(q) < MIN_QUOTE_CHARS:
        return False
    return q in normalise(chunk_text).casefold()


def build_cloze(source_quote, blank_text):
    """Construct a cloze front and back from the quote and the span to hide.

    Returns (front, back) or None when the span is not in the quote — in which
    case there is no card, rather than a card whose front and back disagree
    with its source.
    """
    quote_n = normalise(source_quote)
    blank_n = normalise(blank_text)
    if not quote_n or not blank_n:
        return None
    if len(blank_n) >= len(quote_n):
        # Blanking the whole sentence leaves nothing to recall from.
        return None

    idx = quote_n.casefold().find(blank_n.casefold())
    if idx == -1:
        return None

    # Slice from the normalised quote so the front is built from the text that
    # was actually validated, not from the raw string.
    actual = quote_n[idx : idx + len(blank_n)]
    front = quote_n[:idx] + CLOZE_BLANK + quote_n[idx + len(blank_n) :]
    return front.strip(), actual.strip()


def validate_card(raw, chunk_text):
    """Return (card, None) or (None, Rejected).

    A basic card needs a front, a back and a grounded quote. A cloze card needs
    a grounded quote and a blank span inside it; its front and back are built
    here.
    """
    kind = (raw.get("type") or "basic").strip().lower()
    quote = (raw.get("source_quote") or "").strip()

    if not quote:
        return None, Rejected("card", "no_source_quote", detail="item carried no quote")
    if not quote_is_grounded(quote, chunk_text):
        return None, Rejected(
            "card",
            "quote_not_in_source",
            quote,
            "the quote does not appear in the page text it claims to come from",
        )

    if kind == "cloze":
        built = build_cloze(quote, raw.get("blank_text") or "")
        if built is None:
            return None, Rejected(
                "card",
                "cloze_blank_not_in_quote",
                quote,
                "the span to blank is not inside the quote, so the card could "
                "not be built from it",
            )
        front, back = built
        return {
            "type": "cloze",
            "front": front,
            "back": back,
            "source_quote": normalise(quote),
        }, None

    front = (raw.get("front") or "").strip()
    back = (raw.get("back") or "").strip()
    if not front or not back:
        return None, Rejected("card", "incomplete", quote, "missing front or back")
    return {
        "type": "basic",
        "front": front,
        "back": back,
        "source_quote": normalise(quote),
    }, None


def validate_exercise(raw, chunk_text):
    """Return (exercise, None) or (None, Rejected)."""
    kind = (raw.get("type") or "").strip().lower()
    quote = (raw.get("source_quote") or "").strip()
    prompt = (raw.get("prompt") or "").strip()

    if kind not in ("mcq", "numeric", "short"):
        return None, Rejected("exercise", "unknown_type", quote, f"type {kind!r}")
    if not prompt:
        return None, Rejected("exercise", "incomplete", quote, "missing prompt")
    if not quote:
        return None, Rejected("exercise", "no_source_quote", detail="item carried no quote")
    if not quote_is_grounded(quote, chunk_text):
        return None, Rejected(
            "exercise",
            "quote_not_in_source",
            quote,
            "the quote does not appear in the page text it claims to come from",
        )

    item = {
        "type": kind,
        "prompt": prompt,
        "explanation": (raw.get("explanation") or "").strip() or None,
        "source_quote": normalise(quote),
        "options": None,
        "correct_answer": None,
        "tolerance": None,
        "rubric": None,
        "rubric_points": None,
    }

    if kind == "mcq":
        options = [str(o).strip() for o in (raw.get("options") or []) if str(o).strip()]
        answer = (raw.get("correct_answer") or "").strip()
        if len(options) < 2:
            return None, Rejected("exercise", "too_few_options", quote, f"{len(options)} options")
        if answer not in options:
            # Otherwise the question is unanswerable: nothing a student can
            # pick would ever be marked correct.
            return None, Rejected(
                "exercise",
                "answer_not_among_options",
                quote,
                "the correct answer is not one of the options",
            )
        item["options"] = options
        item["correct_answer"] = answer

    elif kind == "numeric":
        try:
            float(str(raw.get("correct_answer")).strip())
        except (TypeError, ValueError):
            return None, Rejected(
                "exercise", "answer_not_numeric", quote, f"answer {raw.get('correct_answer')!r}"
            )
        item["correct_answer"] = str(raw.get("correct_answer")).strip()
        try:
            tolerance = abs(float(raw.get("tolerance")))
        except (TypeError, ValueError):
            tolerance = 0.0
        item["tolerance"] = tolerance

    else:  # short
        # v2 of the generation prompt sends `rubric_points` (a list, one
        # checkable claim each); v1 sent `rubric` (a prose list in one
        # string). Both are accepted and both are stored: the list in
        # `rubric_points` for the marker, and a readable rendering in
        # `rubric` so the column keeps meaning the same thing it always did
        # and anything that displays it still works.
        points = raw.get("rubric_points")
        if not isinstance(points, list):
            points = raw.get("rubric")
            if isinstance(points, str):
                points = [line.strip(" -*\t") for line in points.splitlines()]
            elif not isinstance(points, list):
                points = []

        points = [str(p).strip() for p in points if str(p or "").strip()]
        points = points[:MAX_RUBRIC_POINTS]
        if not points:
            # Without marking points there is nothing to grade against, and a
            # short answer that can never be marked is worse than no question.
            return None, Rejected("exercise", "no_rubric", quote, "short answer with no rubric")

        item["rubric_points"] = points
        item["rubric"] = "\n".join(f"- {p}" for p in points)

    return item, None


def validate_batch(raw_cards, raw_exercises, chunk_text):
    """Validate one chunk's output. Returns (cards, exercises, rejected)."""
    cards, exercises, rejected = [], [], []

    for raw in raw_cards or []:
        if not isinstance(raw, dict):
            rejected.append(Rejected("card", "malformed", detail=type(raw).__name__))
            continue
        card, reject = validate_card(raw, chunk_text)
        (cards if card else rejected).append(card or reject)

    for raw in raw_exercises or []:
        if not isinstance(raw, dict):
            rejected.append(Rejected("exercise", "malformed", detail=type(raw).__name__))
            continue
        exercise, reject = validate_exercise(raw, chunk_text)
        (exercises if exercise else rejected).append(exercise or reject)

    return cards, exercises, rejected
