"""
The AI provider interface for AnalytIQ Mobile.

Every AI call the student app makes goes through here: ``extract_pages`` now,
``generate_items`` in Phase 3, ``grade_answer`` in Phase 4. Nothing else in the
student module talks to a model directly, which is the point — when the Gemini
API went down during the Luxor demo there was no second path and no clean
failure, and spec §5.4 exists so that cannot happen again.

What "fallback" means here
--------------------------
Only one provider is configured (docs/DECISIONS.md D-006: Gemini, on the
existing key). "Switch to the second provider" has nowhere to go, so writing it
that way would be theatre. The chain is instead:

    primary model → attempts with backoff
    secondary model → attempts with backoff
    → ProviderUnavailable, and the caller leaves the scan recoverable

A second *model* is a real fallback for the failure that actually happened:
one model or endpoint unavailable while the rest of the API is fine. Adding a
second vendor later is a new ``_Backend`` and a config line, not a rewrite.

A circuit breaker per model stops a dead endpoint from being retried by every
worker at once; it is the one from ``blueprints/ai.py``, which has been doing
this job for the professor chat proxy, moved here so there is one copy.
"""

import base64
import json
import logging
import threading
import time

import requests

import config

logger = logging.getLogger(__name__)

EXTRACT_PROMPT_VERSION = "extract_page.v1"
EXTRACT_PDF_PROMPT_VERSION = "extract_pdf.v1"
# v2 asks for `rubric_points` (a list) instead of v1's `rubric` (a string),
# so each marking point can be scored separately in Phase 4c. v1 stays on
# disk: every exercise already generated was produced by it, and
# student_ai_logs.prompt_version points at it.
GENERATE_PROMPT_VERSION = "generate_items.v2"
SOLVE_PROMPT_VERSION = "solve_problem.v1"
GRADE_PROMPT_VERSION = "grade_short.v1"
ASK_PROMPT_VERSION = "ask_card.v1"

#: Last-resort timeout if configuration is missing or nonsensical. A request
#: with no timeout never returns, which is worse than one that fails.
_DEFAULT_TIMEOUT_SECONDS = 60

# Content types Gemini reads directly. HEIC is here because iPhones produce it
# and Gemini accepts it, which saves converting images server-side — and
# therefore saves adding Pillow.
SUPPORTED_MEDIA = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/heic",
    "image/heif",
    "application/pdf",
}


class ProviderError(RuntimeError):
    """Base class for provider failures."""


class ProviderUnavailable(ProviderError):
    """Every model in the chain failed.

    The caller must leave the work retryable — spec §5.4: a scan is never lost.
    """


class ProviderBadResponse(ProviderError):
    """A model answered, but not with the JSON the schema requires.

    Separate from ProviderUnavailable because it means the model is reachable
    and the prompt or the page is the problem. Retrying a different model can
    help; retrying forever cannot.
    """


class _CircuitBreaker:
    """Open after THRESHOLD consecutive failures; half-open after RECOVERY_SECS.

    Lifted from blueprints/ai.py, which has run this for the professor chat
    proxy. Kept per model so a dead primary does not take the fallback with it.
    """

    _THRESHOLD = 5
    _RECOVERY_SECS = 60

    def __init__(self):
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at = 0.0
        self._open = False

    def is_open(self):
        with self._lock:
            if self._open:
                if time.monotonic() - self._opened_at >= self._RECOVERY_SECS:
                    self._open = False  # half-open: let one request probe
                    return False
                return True
            return False

    def record_success(self):
        with self._lock:
            self._failures = 0
            self._open = False

    def record_failure(self):
        with self._lock:
            self._failures += 1
            if self._failures >= self._THRESHOLD:
                self._open = True
                self._opened_at = time.monotonic()


_breakers = {}
_breakers_lock = threading.Lock()


def _breaker_for(model):
    with _breakers_lock:
        if model not in _breakers:
            _breakers[model] = _CircuitBreaker()
        return _breakers[model]


def _model_chain():
    """Models to try, in order, with duplicates and blanks removed."""
    chain = []
    for model in (config.GEMINI_STUDENT_MODEL, config.GEMINI_STUDENT_FALLBACK_MODEL):
        if model and model not in chain:
            chain.append(model)
    return chain


def _load_prompt(name):
    """Read a versioned prompt from prompts/.

    Prompts live on disk rather than in a string literal so a change to one is
    reviewable as a diff and `student_ai_logs.prompt_version` can say which
    text produced which output.
    """
    import os

    path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "prompts", f"{name}.md"
    )
    with open(path, "r", encoding="utf-8") as fh:
        return fh.read()


def _parse_json_response(text):
    """Pull the JSON object out of a model response.

    ``responseMimeType: application/json`` usually makes this unnecessary, but
    models still occasionally wrap output in a fence, so the fence is stripped
    and the outermost object located rather than trusting the whole string.
    """
    content = (text or "").strip()
    if content.startswith("```"):
        content = content[3:]
        if content.lower().startswith("json"):
            content = content[4:]
        content = content.split("```")[0]
    start, end = content.find("{"), content.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise ProviderBadResponse("Model response contained no JSON object")
    try:
        return json.loads(content[start : end + 1])
    except json.JSONDecodeError as exc:
        raise ProviderBadResponse(f"Model response was not valid JSON: {exc}") from exc


def _call_gemini(prompt, media_bytes=None, media_type=None, model=None, timeout=None):
    """One generateContent call. Returns (parsed_json, usage, latency_ms).

    Media is sent inline as base64 rather than via the Files API: page images
    are resized to ~2,000px on the phone (spec §4) and sit far below the inline
    request limit, and inline means no upload to clean up afterwards.
    """
    model = model or config.GEMINI_STUDENT_MODEL
    if config.STUDENT_AI_FORCE_PRIMARY_FAILURE and model == config.GEMINI_STUDENT_MODEL:
        # Deliberate: lets the fallback path be exercised against the real API,
        # not only against mocks. config.validate() rejects this in production.
        raise ProviderError(f"Forced failure of primary model {model} (test switch)")

    api_key = config.GEMINI_API_KEY
    if not api_key:
        raise ProviderUnavailable("GEMINI_API_KEY is not configured")

    parts = [{"text": prompt}]
    if media_bytes is not None:
        if media_type not in SUPPORTED_MEDIA:
            raise ProviderError(f"Unsupported media type for extraction: {media_type}")
        parts.append(
            {
                "inline_data": {
                    "mime_type": media_type,
                    "data": base64.b64encode(media_bytes).decode("ascii"),
                }
            }
        )

    gen_config = {
        "temperature": 0.1,  # transcription, not invention
        "maxOutputTokens": 8192,
        "responseMimeType": "application/json",
    }
    if "2.5" in model or "3." in model:
        # Thinking tokens corrupt structured JSON output on these models.
        gen_config["thinkingConfig"] = {"thinkingBudget": 0}

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"

    # Resolved explicitly rather than inline as `timeout or config...`: if both
    # were ever falsy that expression yields None, and requests treats None as
    # "wait forever" — a worker hung on one page with no way to notice.
    request_timeout = timeout if timeout else config.GEMINI_TIMEOUT
    if not request_timeout or request_timeout <= 0:
        request_timeout = _DEFAULT_TIMEOUT_SECONDS

    t0 = time.monotonic()
    response = requests.post(
        url,
        headers={"Content-Type": "application/json"},
        json={"contents": [{"parts": parts}], "generationConfig": gen_config},
        timeout=request_timeout,
    )
    latency_ms = int((time.monotonic() - t0) * 1000)

    if not response.ok:
        detail = ""
        try:
            detail = response.json().get("error", {}).get("message", "")
        except Exception:
            detail = response.text[:200]
        raise ProviderError(f"Gemini {model} returned {response.status_code}: {detail}")

    data = response.json()
    candidates = data.get("candidates") or []
    if not candidates:
        # Usually a safety block: reachable model, unusable answer.
        raise ProviderBadResponse(f"Gemini {model} returned no candidates")

    try:
        text = candidates[0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError) as exc:
        raise ProviderBadResponse(f"Gemini {model} response had no text part: {exc}") from exc

    usage = data.get("usageMetadata", {})
    return (
        _parse_json_response(text),
        {
            "tokens_in": usage.get("promptTokenCount"),
            "tokens_out": usage.get("candidatesTokenCount"),
            "model": model,
            "provider": "gemini",
        },
        latency_ms,
    )


def call_with_fallback(prompt, media_bytes=None, media_type=None, validate=None):
    """Try each model in turn, with backoff, then give up cleanly.

    Returns (parsed_json, meta). Raises ProviderUnavailable when every model in
    the chain is exhausted — callers treat that as retryable and must not throw
    the student's scan away.

    ``validate`` is a callable raising ProviderBadResponse when a *parseable*
    response is nonetheless unusable — right JSON syntax, wrong shape. It runs
    inside the retry loop on purpose: schema validation done after this
    function returns would let a primary model answering ``{}`` once doom the
    whole job without the fallback model ever being tried.
    """
    attempts = max(1, config.STUDENT_AI_MAX_ATTEMPTS)
    last_error = None
    tried = []

    for model in _model_chain():
        breaker = _breaker_for(model)
        if breaker.is_open():
            logger.warning("Skipping %s: circuit breaker open", model)
            tried.append(f"{model} (breaker open)")
            continue

        for attempt in range(1, attempts + 1):
            try:
                parsed, meta, latency_ms = _call_gemini(
                    prompt, media_bytes=media_bytes, media_type=media_type, model=model
                )
                if validate is not None:
                    validate(parsed)  # may raise ProviderBadResponse -> retry/fall back
                breaker.record_success()
                meta["latency_ms"] = latency_ms
                meta["attempts"] = attempt
                meta["fell_back"] = model != _model_chain()[0]
                return parsed, meta
            except ProviderBadResponse as exc:
                # The model is up; the answer was unusable. One more attempt on
                # this model, then the next model, rather than hammering it.
                last_error = exc
                breaker.record_failure()
                logger.warning("%s bad response (attempt %d/%d): %s", model, attempt, attempts, exc)
            except (ProviderError, requests.RequestException) as exc:
                last_error = exc
                breaker.record_failure()
                logger.warning("%s failed (attempt %d/%d): %s", model, attempt, attempts, exc)

            if attempt < attempts:
                time.sleep(config.STUDENT_AI_BACKOFF_SECONDS * (2 ** (attempt - 1)))

        tried.append(model)

    raise ProviderUnavailable(
        f"Every model failed (tried: {', '.join(tried) or 'none'}). Last error: {last_error}"
    )


# ---------------------------------------------------------------------------
# The interface itself (spec §5.4)
# ---------------------------------------------------------------------------


def extract_page(media_bytes, media_type):
    """Read one page into structured text.

    Returns (fields, meta) where fields carries page_text, headings, formulas,
    tables, diagram_notes and confidence, normalised to the right types so a
    caller never has to guard against a model returning a string where a list
    belongs.
    """
    parsed, meta = call_with_fallback(
        _load_prompt(EXTRACT_PROMPT_VERSION), media_bytes=media_bytes, media_type=media_type
    )
    meta["prompt_version"] = EXTRACT_PROMPT_VERSION
    return normalise_extraction(parsed), meta


def normalise_extraction(parsed):
    """Coerce a model's JSON into the shape the database expects.

    Models are inconsistent about list-vs-string and about omitting keys
    entirely. Normalising here means the storage layer and the UI can both
    assume the shape, and a sloppy response degrades to an empty field rather
    than a 500.
    """

    def as_list(value):
        if value is None:
            return []
        if isinstance(value, list):
            return [str(v) for v in value if str(v).strip()]
        return [str(value)] if str(value).strip() else []

    try:
        confidence = float(parsed.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0

    return {
        "page_text": str(parsed.get("page_text") or ""),
        "headings": as_list(parsed.get("headings")),
        "formulas": as_list(parsed.get("formulas")),
        "tables": as_list(parsed.get("tables")),
        "diagram_notes": str(parsed.get("diagram_notes") or ""),
        "confidence": max(0.0, min(1.0, confidence)),
    }


def extract_pdf(pdf_bytes):
    """Read a whole scanned PDF in one call. Returns (list_of_fields, meta).

    Only for PDFs with no text layer — one with text is read by pypdf for
    nothing (see services/student/extract.py). One call for the document
    rather than one per page is both cheaper and the only way to keep page
    order coherent, since the model sees the pages together.
    """

    def _must_have_pages(result):
        pages = result.get("pages")
        if not isinstance(pages, list) or not pages:
            raise ProviderBadResponse("PDF extraction returned no pages")

    parsed, meta = call_with_fallback(
        _load_prompt(EXTRACT_PDF_PROMPT_VERSION),
        media_bytes=pdf_bytes,
        media_type="application/pdf",
        validate=_must_have_pages,
    )
    meta["prompt_version"] = EXTRACT_PDF_PROMPT_VERSION
    raw_pages = parsed["pages"]

    # Trust document order, not the model's page_no: a model that miscounts
    # would otherwise silently reorder or collide pages.
    return [normalise_extraction(p if isinstance(p, dict) else {}) for p in raw_pages], meta


def generate_items(chunk_text, heading=None):
    """Flashcards and exercises from one chunk. Returns (raw_items, meta).

    The output is deliberately *not* trusted here. Every item claims a
    source_quote, and services/student/validate.py checks each one against the
    chunk in code before anything is stored — see spec §5.2. This function's
    job is to get a well-shaped response, not a true one.
    """
    prompt = _load_prompt(GENERATE_PROMPT_VERSION)
    if heading:
        prompt += f"\n\n## This passage\n\nIt appears under the heading: {heading}\n"
    prompt += f"\n\n## Passage\n\n{chunk_text}\n"

    def _must_have_items(result):
        cards = result.get("cards")
        exercises = result.get("exercises")
        if not isinstance(cards, list) or not isinstance(exercises, list):
            raise ProviderBadResponse("generation response had no cards/exercises lists")
        if not cards and not exercises:
            raise ProviderBadResponse("generation returned nothing at all")

    parsed, meta = call_with_fallback(prompt, validate=_must_have_items)
    meta["prompt_version"] = GENERATE_PROMPT_VERSION
    return (
        {"cards": parsed.get("cards") or [], "exercises": parsed.get("exercises") or []},
        meta,
    )


def solve_problem(media_bytes, media_type):
    """Read one problem from an image and propose steps. Returns (fields, meta).

    As with generate_items, the response is *not* trusted here. The model
    proposes an `expression` per step and this function only checks the shape;
    services/student/solve.py computes every value and decides what is
    verified. A step that arrives with a `result` has it discarded — see the
    "the model never supplies a number" contract in that module.

    A model that declines (unreadable photo, a problem it cannot set up) is a
    legitimate answer, not a bad response: `steps` is empty and `cannot_solve`
    says why. Validation therefore accepts that shape rather than retrying
    against a photo that will not get sharper on the second attempt.
    """

    def _must_be_a_solve(result):
        if not isinstance(result, dict):
            raise ProviderBadResponse("solve response was not an object")
        steps = result.get("steps")
        if steps is None and not result.get("cannot_solve"):
            raise ProviderBadResponse("solve response had neither steps nor cannot_solve")
        if steps is not None and not isinstance(steps, list):
            raise ProviderBadResponse("solve response steps was not a list")
        if not steps and not result.get("cannot_solve"):
            raise ProviderBadResponse("solve returned no steps and gave no reason")
        for step in steps or []:
            if not isinstance(step, dict):
                raise ProviderBadResponse("a solve step was not an object")
            if not str(step.get("explain") or "").strip():
                raise ProviderBadResponse("a solve step had no explanation")

    parsed, meta = call_with_fallback(
        _load_prompt(SOLVE_PROMPT_VERSION),
        media_bytes=media_bytes,
        media_type=media_type,
        validate=_must_be_a_solve,
    )
    meta["prompt_version"] = SOLVE_PROMPT_VERSION
    return normalise_solve(parsed), meta


def normalise_solve(parsed):
    """Coerce a solve response into the shape the verifier and database expect.

    Drops anything the model should not be supplying: a `result` or `verified`
    on a step is removed here rather than later, so no code downstream has to
    remember that those fields are untrustworthy.
    """
    parsed = parsed if isinstance(parsed, dict) else {}

    steps = []
    for raw in parsed.get("steps") or []:
        if not isinstance(raw, dict):
            continue
        expression = raw.get("expression")
        steps.append(
            {
                "explain": str(raw.get("explain") or "").strip(),
                "expression": (
                    expression.strip()
                    if isinstance(expression, str) and expression.strip()
                    else None
                ),
            }
        )

    def text(key):
        value = parsed.get(key)
        return value.strip() if isinstance(value, str) and value.strip() else None

    return {
        "problem": text("problem"),
        "problem_latex": text("problem_latex"),
        "topic": text("topic"),
        "steps": steps,
        "final_answer": text("final_answer"),
        "note": text("note"),
        "cannot_solve": text("cannot_solve"),
    }


def grade_answer(prompt_text, points, answer):
    """Ask for per-point claims about one short answer. Returns (claims, meta).

    Returns only what the model *claims*. It is given no way to state a score,
    and services/student/rubric.py checks each claimed quote against the
    student's own answer before anything counts — see the contract in that
    module. This function's job is a well-shaped response, not a fair one.

    `points` is the rubric as a list of strings; they are numbered here so the
    model's `point_index` means something unambiguous on the way back.
    """
    numbered = "\n".join(f"{i}. {point}" for i, point in enumerate(points))
    text = (
        _load_prompt(GRADE_PROMPT_VERSION)
        + "\n\n## The marking points\n\n"
        + numbered
        + "\n\n## The student's answer\n\n"
        + str(answer or "")
        + "\n\n## The question they were answering\n\n"
        + str(prompt_text or "")
        + "\n"
    )

    def _must_be_claims(result):
        claims = (result or {}).get("claims")
        if not isinstance(claims, list):
            raise ProviderBadResponse("grading response had no claims list")
        if not claims:
            raise ProviderBadResponse("grading returned no claims at all")

    parsed, meta = call_with_fallback(text, validate=_must_be_claims)
    meta["prompt_version"] = GRADE_PROMPT_VERSION
    return normalise_claims(parsed, len(points)), meta


def normalise_claims(parsed, point_count):
    """Coerce a grading response into the shape rubric.apply_claims expects.

    Drops anything the model should not be sending: a `score`, a `grade`, a
    `correct`. Those are computed from verified evidence and there is no path
    by which a model-supplied one could be used, so they are removed at the
    boundary rather than ignored later.
    """
    out = []
    for raw in (parsed or {}).get("claims") or []:
        if not isinstance(raw, dict):
            continue
        try:
            index = int(raw.get("point_index"))
        except (TypeError, ValueError):
            continue
        if not 0 <= index < point_count:
            continue
        out.append(
            {
                "point_index": index,
                "met": bool(raw.get("met")),
                "evidence": str(raw.get("evidence") or "").strip(),
                "note": str(raw.get("note") or "").strip() or None,
            }
        )
    return out


# ---------------------------------------------------------------------------
# Ask about this card (N3, D-058)
# ---------------------------------------------------------------------------

ASK_MAX_ANSWER_CHARS = 2000


def ask_about_card(card, page_text, question, history=None):
    """One question about one card. Returns ({"answer", "quote"}, meta).

    Returns what the model *claims*: the quote is checked against the page by
    the caller (services/student/ask.py), never trusted here.
    """
    turns = []
    for turn in history or []:
        who = "Student" if turn.get("role") == "user" else "Tutor"
        turns.append(f"{who}: {turn.get('text', '')}")
    text = (
        _load_prompt(ASK_PROMPT_VERSION)
        + "\n\n## The card\n\nFront: "
        + str(card.get("front") or "")
        + "\nBack: "
        + str(card.get("back") or "")
        + "\n\n## The page the card was made from\n\n"
        + str(page_text or "(no page text available)")
        + "\n\n## The conversation so far\n\n"
        + ("\n".join(turns) if turns else "(none)")
        + "\n\n## The student's question\n\n"
        + str(question or "")
        + "\n"
    )

    def _must_be_an_answer(result):
        answer = (result or {}).get("answer")
        if not isinstance(answer, str) or not answer.strip():
            raise ProviderBadResponse("ask response had no answer")

    parsed, meta = call_with_fallback(text, validate=_must_be_an_answer)
    meta["prompt_version"] = ASK_PROMPT_VERSION
    quote = parsed.get("quote")
    return {
        "answer": parsed["answer"].strip()[:ASK_MAX_ANSWER_CHARS],
        "quote": quote.strip() if isinstance(quote, str) and quote.strip() else None,
    }, meta
