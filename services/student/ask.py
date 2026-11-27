"""
"Ask about this card" (N3, D-058).

The same rule as every other student feature: do not validate what the
model claims; construct the trusted field yourself.

| Phase | The trusted field | Where it comes from |
|---|---|---|
| 3 | the source quote | located in the student's own text |
| N3 | the answer's citation | located in the card's own page |

The model may *say* it used a sentence from the page. The citation shown to
the student exists only if that sentence is really there. If it is not, the
answer is still shown, but labelled as not from the page, so a confident
paraphrase can never pass for the student's own material.
"""

from services.student import provider
from services.student.validate import normalise, quote_is_grounded

MAX_QUESTION_CHARS = 500
MAX_HISTORY_TURNS = 6
MAX_TURN_CHARS = 1000


class AskInputError(ValueError):
    """The request itself is unusable: say why, ask for nothing."""


def clean_question(raw):
    question = normalise(raw if isinstance(raw, str) else "")
    if not question:
        raise AskInputError("Type a question first.")
    if len(question) > MAX_QUESTION_CHARS:
        raise AskInputError(f"Keep the question under {MAX_QUESTION_CHARS} characters.")
    return question


def clean_history(raw):
    """The last few turns, as [{"role": "user"|"assistant", "text": str}].

    Conversations are not stored server-side (D-058); the app sends the recent
    turns for context. Anything malformed is dropped rather than refused: it
    is context, not the question.
    """
    if not isinstance(raw, list):
        return []
    turns = []
    for item in raw[-MAX_HISTORY_TURNS:]:
        if not isinstance(item, dict):
            continue
        role = item.get("role")
        text = item.get("text")
        if role in ("user", "assistant") and isinstance(text, str) and text.strip():
            turns.append({"role": role, "text": text.strip()[:MAX_TURN_CHARS]})
    return turns


def answer(card, page_text, page_no, question, history):
    """Ask the model, then build the citation from the page itself.

    Returns (response_dict, meta). The citation is the page's own words,
    taken from the page text, never the model's rendering of them.
    """
    claimed, meta = provider.ask_about_card(card, page_text, question, history)
    quote = claimed.get("quote")
    citation = None
    if quote and page_text and quote_is_grounded(quote, page_text):
        citation = {"page_no": page_no, "quote": _span_from_page(quote, page_text)}
    return {
        "answer": claimed["answer"],
        "citation": citation,
        "from_page": citation is not None,
    }, meta


def _span_from_page(quote, page_text):
    """The matching words as they appear on the page.

    quote_is_grounded compares folded text (case, whitespace, smart quotes).
    What is shown is the page's own spelling, so the citation reads exactly
    as the slide does, not as the model typed it.
    """
    folded_quote = normalise(quote).casefold()
    page = normalise(page_text)
    folded_page = page.casefold()
    start = folded_page.find(folded_quote)
    # casefold can change a string's length ("ß" -> "ss"); then positions in
    # the folded text no longer line up with the original, so fall back to
    # the normalised quote rather than slice the wrong words.
    if start == -1 or len(folded_page) != len(page):
        return normalise(quote)
    return page[start : start + len(folded_quote)]
