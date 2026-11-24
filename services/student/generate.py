"""
Generation: chunks in, grounded cards and exercises out (spec §8.3–§8.4).

The order here is the whole design:

    chunk  ->  model  ->  **validate in code**  ->  dedupe  ->  store

Nothing a model returns reaches the database without passing
``services/student/validate.py``, which checks each item's quoted sentence
really is in the chunk it claims to come from. That is the difference between
"grounded, not invented" being a property of the product and being a sentence
in a spec.

Rejections are counted and sampled rather than swallowed. The student is told
how many items were dropped (Adam's call, 2026-11-24): a dropped item is
evidence the grounding is working, and a *high* reject rate is a prompt problem
that should be visible rather than showing up as a quietly thinner deck.
"""

import logging

from services.student import provider
from services.student.chunk import dedupe
from services.student.validate import validate_batch

logger = logging.getLogger(__name__)

#: Keep a few rejected items per job so the student can see what was dropped
#: and we can tell a prompt problem from a page problem. Not all of them: a
#: pathological run should not write a megabyte of JSON.
MAX_REJECTED_SAMPLES = 10


class GenerationResult:
    """What one generation pass produced, ready to store."""

    __slots__ = (
        "cards",
        "exercises",
        "rejected",
        "tokens_in",
        "tokens_out",
        "provider",
        "model",
        "prompt_version",
        "chunks_done",
        "chunks_failed",
    )

    def __init__(self):
        self.cards = []
        self.exercises = []
        self.rejected = []
        self.tokens_in = 0
        self.tokens_out = 0
        self.provider = None
        self.model = None
        self.prompt_version = None
        self.chunks_done = 0
        self.chunks_failed = 0

    @property
    def items_generated(self):
        return len(self.cards) + len(self.exercises)

    @property
    def items_rejected(self):
        return len(self.rejected)

    def rejected_samples(self):
        return [r.as_dict() for r in self.rejected[:MAX_REJECTED_SAMPLES]]


def generate_for_chunks(chunks, on_chunk=None):
    """Generate from each chunk, validating before anything is kept.

    Args:
        chunks: Chunk objects from services.student.chunk.
        on_chunk: optional callback(index, total) for progress.

    A chunk whose model call fails is counted and skipped rather than failing
    the whole run: nineteen good chunks should not be thrown away because the
    twentieth timed out. The caller decides whether the failures matter.
    """
    result = GenerationResult()
    total = len(chunks)

    for i, chunk in enumerate(chunks, start=1):
        if on_chunk:
            on_chunk(i, total)
        try:
            raw, meta = provider.generate_items(chunk.text, heading=chunk.heading)
        except provider.ProviderError as exc:
            # Includes ProviderUnavailable: every model failed for this chunk.
            logger.warning("Generation failed for chunk %d/%d: %s", i, total, exc)
            result.chunks_failed += 1
            continue

        result.provider = meta.get("provider") or result.provider
        result.model = meta.get("model") or result.model
        result.prompt_version = meta.get("prompt_version") or result.prompt_version
        result.tokens_in += meta.get("tokens_in") or 0
        result.tokens_out += meta.get("tokens_out") or 0

        cards, exercises, rejected = validate_batch(
            raw.get("cards"), raw.get("exercises"), chunk.text
        )

        # Attribute every surviving item to the pages it came from, so the deck
        # can link back to the page and regeneration knows what to replace.
        for item in cards + exercises:
            item["page_ids"] = list(chunk.page_ids)
            item["chunk_index"] = chunk.index

        result.cards.extend(cards)
        result.exercises.extend(exercises)
        result.rejected.extend(rejected)
        result.chunks_done += 1

        if rejected:
            logger.info(
                "Chunk %d/%d: kept %d card(s) and %d exercise(s), rejected %d",
                i,
                total,
                len(cards),
                len(exercises),
                len(rejected),
            )

    # Chunks overlap, so the same definition can be seen twice. Dedupe across
    # the whole run rather than per chunk, which is where the duplicates are.
    before_cards, before_exercises = len(result.cards), len(result.exercises)
    result.cards = dedupe(result.cards, key=lambda c: f"{c['front']} {c['back']}")
    result.exercises = dedupe(result.exercises, key=lambda e: e["prompt"])
    dropped = (before_cards - len(result.cards)) + (before_exercises - len(result.exercises))
    if dropped:
        logger.info("Removed %d near-duplicate item(s) across chunks", dropped)

    logger.info(
        "Generation: %d chunk(s) done, %d failed, %d item(s) kept, %d rejected",
        result.chunks_done,
        result.chunks_failed,
        result.items_generated,
        result.items_rejected,
    )
    return result
