"""
tests/unit/test_student_generate.py — chunking, generation and regeneration.

Three properties worth protecting:

  * chunking groups by topic and records which pages each chunk covers, which
    is what makes regeneration proportional to an edit;
  * nothing reaches storage without passing the validator;
  * a regeneration never destroys a card the student edited or has been
    reviewing.
"""

from unittest.mock import MagicMock, patch

import pytest

from services.student import generate as generation
from services.student import provider
from services.student.chunk import (
    CHUNK_CHARS,
    Chunk,
    build_chunks,
    chunks_for_pages,
    dedupe,
    jaccard,
)
from workers import student_tasks

CHUNK_TEXT = (
    "Net Present Value discounts future cash flows to today using a required rate of return. "
    "A project is accepted when its NPV is greater than zero."
)
REAL_QUOTE = "A project is accepted when its NPV is greater than zero."


def _page(i, text, headings=None):
    return {"id": f"p{i}", "page_no": i, "extracted_text": text, "headings": headings or []}


class TestChunking:
    def test_a_heading_starts_a_new_topic(self):
        pages = [
            _page(1, "NPV " + "x " * 300, ["Net Present Value"]),
            _page(2, "more NPV " + "y " * 300),
            _page(3, "IRR " + "z " * 300, ["Internal Rate of Return"]),
        ]
        chunks = build_chunks(pages)
        assert len(chunks) == 2
        assert chunks[0].page_ids == ["p1", "p2"] and chunks[1].page_ids == ["p3"]

    def test_tiny_title_slides_do_not_each_become_a_call(self):
        """Every slide having a heading must not mean one model call per slide."""
        pages = [_page(i, f"Slide {i}", [f"Title {i}"]) for i in range(1, 6)]
        assert len(build_chunks(pages)) == 1

    def test_a_page_larger_than_a_chunk_is_split_but_still_attributed(self):
        pages = [_page(1, "A. " * (CHUNK_CHARS // 2), ["Big"])]
        chunks = build_chunks(pages)
        assert len(chunks) > 1
        assert {pid for c in chunks for pid in c.page_ids} == {"p1"}

    def test_pages_with_no_text_are_skipped(self):
        assert build_chunks([_page(1, ""), _page(2, "   ")]) == []

    def test_chunks_for_pages_selects_only_what_overlaps(self):
        """The mechanism that keeps a one-page correction cheap."""
        chunks = [Chunk("a", ["p1", "p2"], None, 0), Chunk("b", ["p3"], None, 1)]
        assert [c.index for c in chunks_for_pages(chunks, ["p3"])] == [1]
        assert chunks_for_pages(chunks, []) == []

    def test_dedupe_removes_near_duplicates_from_overlapping_chunks(self):
        items = [{"q": "What is NPV?"}, {"q": "What is NPV ?"}, {"q": "Define the IRR rate"}]
        assert len(dedupe(items, key=lambda i: i["q"])) == 2

    def test_jaccard_is_symmetric_and_bounded(self):
        assert jaccard("a b c", "a b c") == 1.0
        assert jaccard("a b", "c d") == 0.0
        assert jaccard("", "anything") == 0.0


class TestGeneration:
    def _response(self, cards, exercises=None):
        return (
            {"cards": cards, "exercises": exercises or []},
            {
                "provider": "gemini",
                "model": "flash",
                "tokens_in": 10,
                "tokens_out": 5,
                "prompt_version": "generate_items.v1",
            },
        )

    def test_a_fabricated_card_never_reaches_the_result(self):
        """The planted-fake-card test named in the spec's Phase 3 criterion."""
        good = {"type": "basic", "front": "Q?", "back": "A", "source_quote": REAL_QUOTE}
        planted = {
            "type": "basic",
            "front": "Q?",
            "back": "A",
            "source_quote": "WACC is the weighted average cost of capital.",
        }

        with patch.object(
            provider, "generate_items", lambda t, heading=None: self._response([good, planted])
        ):
            result = generation.generate_for_chunks([Chunk(CHUNK_TEXT, ["p1"], None, 0)])

        assert len(result.cards) == 1
        assert result.items_rejected == 1
        assert result.rejected[0].reason == "quote_not_in_source"

    def test_items_carry_the_pages_they_came_from(self):
        card = {"type": "basic", "front": "Q?", "back": "A", "source_quote": REAL_QUOTE}
        with patch.object(
            provider, "generate_items", lambda t, heading=None: self._response([card])
        ):
            result = generation.generate_for_chunks([Chunk(CHUNK_TEXT, ["p1", "p2"], None, 0)])
        assert result.cards[0]["page_ids"] == ["p1", "p2"]

    def test_one_failing_chunk_does_not_lose_the_others(self):
        card = {"type": "basic", "front": "Q?", "back": "A", "source_quote": REAL_QUOTE}

        def half_fail(text, heading=None):
            if "IRR" in text:
                raise provider.ProviderUnavailable("every model failed")
            return self._response([card])

        chunks = [
            Chunk(CHUNK_TEXT, ["p1"], None, 0),
            Chunk("IRR is the rate at which NPV is zero.", ["p2"], None, 1),
        ]
        with patch.object(provider, "generate_items", half_fail):
            result = generation.generate_for_chunks(chunks)

        assert result.chunks_done == 1 and result.chunks_failed == 1
        assert result.items_generated == 1

    def test_tokens_are_summed_across_chunks(self):
        card = {"type": "basic", "front": "Q?", "back": "A", "source_quote": REAL_QUOTE}
        with patch.object(
            provider, "generate_items", lambda t, heading=None: self._response([card])
        ):
            result = generation.generate_for_chunks(
                [Chunk(CHUNK_TEXT, ["p1"], None, 0), Chunk(CHUNK_TEXT, ["p2"], None, 1)]
            )
        assert result.tokens_in == 20 and result.tokens_out == 10

    def test_rejected_samples_are_capped(self):
        planted = {
            "type": "basic",
            "front": "Q?",
            "back": "A",
            "source_quote": "An invented sentence that is not on the page at all.",
        }
        many = [planted] * 30
        with patch.object(provider, "generate_items", lambda t, heading=None: self._response(many)):
            result = generation.generate_for_chunks([Chunk(CHUNK_TEXT, ["p1"], None, 0)])
        assert result.items_rejected == 30
        assert len(result.rejected_samples()) == generation.MAX_REJECTED_SAMPLES

    def test_duplicate_cards_from_overlapping_chunks_are_removed(self):
        card = {
            "type": "basic",
            "front": "What is NPV?",
            "back": "Net present value",
            "source_quote": REAL_QUOTE,
        }
        with patch.object(
            provider, "generate_items", lambda t, heading=None: self._response([card])
        ):
            result = generation.generate_for_chunks(
                [Chunk(CHUNK_TEXT, ["p1"], None, 0), Chunk(CHUNK_TEXT, ["p2"], None, 1)]
            )
        assert len(result.cards) == 1


class TestRegenerationProtectsWork:
    """A regeneration must not throw away what the student has invested in."""

    @pytest.fixture
    def cursor(self):
        cur = MagicMock()
        cur.fetchone.return_value = None
        cur.fetchall.return_value = []
        return cur

    def test_edited_and_reviewed_cards_are_identified_as_protected(self, cursor):
        cursor.fetchall.return_value = [("card-edited",), ("card-reviewed",)]
        protected = student_tasks._protected_card_ids(cursor, ["p1"])
        assert protected == {"card-edited", "card-reviewed"}
        sql = str(cursor.execute.call_args)
        assert "user_edited" in sql and "reps" in sql

    def test_no_pages_means_nothing_protected_and_no_query(self, cursor):
        assert student_tasks._protected_card_ids(cursor, []) == set()
        cursor.execute.assert_not_called()

    def test_a_first_run_has_no_pages_to_regenerate(self, cursor):
        """With no previous successful generation this is a first run."""
        cursor.fetchone.return_value = None
        assert student_tasks._pages_edited_since_last_generation(cursor, "s1", []) == []

    def test_only_pages_edited_after_the_last_run_count(self, cursor):
        from datetime import datetime, timedelta

        last_run = datetime(2026, 11, 24, 12, 0, 0)
        cursor.fetchone.return_value = (last_run,)
        pages = [
            {"id": "p1", "user_edited": True, "updated_at": last_run - timedelta(hours=1)},
            {"id": "p2", "user_edited": True, "updated_at": last_run + timedelta(hours=1)},
            {"id": "p3", "user_edited": False, "updated_at": last_run + timedelta(hours=2)},
        ]
        stale = student_tasks._pages_edited_since_last_generation(cursor, "s1", pages)
        assert stale == ["p2"]
