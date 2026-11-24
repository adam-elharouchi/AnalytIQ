"""
tests/unit/test_student_validate.py — the grounding contract (spec §5.2, §8.4).

This is the file that decides whether "grounded, not invented" is a property of
the product or a sentence in a spec. Accordingly most of it is written as
attacks: fabrications a model plausibly produces, each of which must be
rejected. A validator that only ever sees valid input has not been tested.

The case worth staring at is `test_a_single_changed_word_is_rejected`. Swapping
"greater" for "less" inverts the meaning of the sentence while leaving it 95%
similar to the source. Any fuzzy-ratio matcher accepts it. That is exactly why
words are never normalised here.
"""

import pytest

from services.student.validate import (
    MIN_QUOTE_CHARS,
    build_cloze,
    normalise,
    quote_is_grounded,
    validate_batch,
    validate_card,
    validate_exercise,
)

CHUNK = (
    "Net Present Value discounts future cash flows to today using a required rate of return.\n"
    "A project is accepted when its NPV is greater than zero.\n"
    "The internal rate of return is the discount rate at which NPV equals zero."
)

REAL_QUOTE = "A project is accepted when its NPV is greater than zero."


def _basic(quote, front="Q about the passage?", back="An answer"):
    return {"type": "basic", "front": front, "back": back, "source_quote": quote}


class TestFabricationsAreRejected:
    def test_an_invented_sentence_is_rejected(self):
        card, reject = validate_card(_basic("WACC is the weighted average cost of capital."), CHUNK)
        assert card is None and reject.reason == "quote_not_in_source"

    def test_a_paraphrase_of_a_real_sentence_is_rejected(self):
        """Close is not grounded. A paraphrase is the model's words, not the page's."""
        card, reject = validate_card(
            _basic("A project should be accepted if the NPV is positive."), CHUNK
        )
        assert card is None and reject.reason == "quote_not_in_source"

    def test_a_single_changed_word_is_rejected(self):
        """'greater' -> 'less' inverts the meaning while staying 95% similar.

        This is the case that rules out fuzzy matching entirely.
        """
        card, reject = validate_card(
            _basic("A project is accepted when its NPV is less than zero."), CHUNK
        )
        assert card is None and reject.reason == "quote_not_in_source"

    def test_two_sentences_stitched_together_are_rejected(self):
        card, reject = validate_card(
            _basic(REAL_QUOTE + " WACC is used as the discount rate."), CHUNK
        )
        assert card is None and reject.reason == "quote_not_in_source"

    def test_a_quote_too_short_to_prove_anything_is_rejected(self):
        """'NPV' appears on the page but grounds nothing."""
        card, reject = validate_card(_basic("NPV"), CHUNK)
        assert card is None and reject.reason == "quote_not_in_source"

    def test_the_minimum_length_is_enforced_not_incidental(self):
        short = "x" * (MIN_QUOTE_CHARS - 1)
        assert quote_is_grounded(short, short) is False

    def test_a_missing_quote_is_rejected(self):
        card, reject = validate_card(_basic(""), CHUNK)
        assert card is None and reject.reason == "no_source_quote"

    def test_a_card_missing_its_answer_is_rejected(self):
        card, reject = validate_card(_basic(REAL_QUOTE, back=""), CHUNK)
        assert card is None and reject.reason == "incomplete"

    def test_a_non_dict_item_does_not_crash_the_batch(self):
        cards, _ex, rejected = validate_batch(["not a dict", None], [], CHUNK)
        assert cards == [] and len(rejected) == 2
        assert all(r.reason == "malformed" for r in rejected)


class TestGroundedItemsSurvive:
    def test_an_exact_quote_is_accepted(self):
        card, reject = validate_card(_basic(REAL_QUOTE), CHUNK)
        assert reject is None and card["source_quote"] == REAL_QUOTE

    def test_reflowed_whitespace_is_tolerated(self):
        """PDFs wrap mid-sentence; the sentence is still the same sentence."""
        card, _ = validate_card(
            _basic("A project is accepted\n   when its NPV is   greater than zero."), CHUNK
        )
        assert card is not None

    def test_smart_punctuation_is_folded(self):
        chunk = "The firm’s cost of capital — its hurdle rate — is eight percent."
        card, _ = validate_card(
            _basic("The firm's cost of capital - its hurdle rate - is eight percent."), chunk
        )
        assert card is not None

    def test_case_differences_are_tolerated(self):
        card, _ = validate_card(_basic(REAL_QUOTE.upper()), CHUNK)
        assert card is not None

    def test_accent_composition_does_not_break_grounding(self):
        chunk = "The expected value is calculated naïvely from the sample mean here."
        decomposed = "The expected value is calculated naïvely from the sample mean here."
        assert quote_is_grounded(decomposed, chunk)


class TestClozeIsConstructedNotTrusted:
    def test_front_and_back_are_built_from_the_quote(self):
        card, reject = validate_card(
            {"type": "cloze", "source_quote": REAL_QUOTE, "blank_text": "greater than zero"},
            CHUNK,
        )
        assert reject is None
        assert card["back"] == "greater than zero"
        assert "greater than zero" not in card["front"]
        # The front, with the blank filled back in, is the source sentence.
        assert card["front"].replace("……", card["back"]) == REAL_QUOTE

    def test_a_blank_not_inside_the_quote_yields_no_card(self):
        """The model cannot smuggle in a word the sentence does not contain."""
        card, reject = validate_card(
            {"type": "cloze", "source_quote": REAL_QUOTE, "blank_text": "weighted average"},
            CHUNK,
        )
        assert card is None and reject.reason == "cloze_blank_not_in_quote"

    def test_blanking_the_whole_sentence_yields_no_card(self):
        card, reject = validate_card(
            {"type": "cloze", "source_quote": REAL_QUOTE, "blank_text": REAL_QUOTE}, CHUNK
        )
        assert card is None and reject.reason == "cloze_blank_not_in_quote"

    def test_a_cloze_on_an_ungrounded_quote_is_rejected_first(self):
        card, reject = validate_card(
            {
                "type": "cloze",
                "source_quote": "Invented sentence about the cost of capital.",
                "blank_text": "cost of capital",
            },
            CHUNK,
        )
        assert card is None and reject.reason == "quote_not_in_source"

    def test_build_cloze_returns_none_rather_than_a_broken_card(self):
        assert build_cloze("", "x") is None
        assert build_cloze("a sentence", "") is None


class TestExercises:
    def _mcq(self, **over):
        item = {
            "type": "mcq",
            "prompt": "When is a project accepted?",
            "options": ["NPV > 0", "NPV < 0", "IRR = 0", "Never"],
            "correct_answer": "NPV > 0",
            "source_quote": REAL_QUOTE,
        }
        item.update(over)
        return item

    def test_a_grounded_mcq_is_accepted(self):
        ex, reject = validate_exercise(self._mcq(), CHUNK)
        assert reject is None and ex["correct_answer"] == "NPV > 0"

    def test_an_answer_not_among_the_options_is_rejected(self):
        """Otherwise nothing the student can pick is ever marked correct."""
        ex, reject = validate_exercise(self._mcq(correct_answer="NPV = 7"), CHUNK)
        assert ex is None and reject.reason == "answer_not_among_options"

    def test_too_few_options_is_rejected(self):
        ex, reject = validate_exercise(self._mcq(options=["Only one"]), CHUNK)
        assert ex is None and reject.reason == "too_few_options"

    def test_a_numeric_answer_that_is_not_a_number_is_rejected(self):
        ex, reject = validate_exercise(
            {
                "type": "numeric",
                "prompt": "What is the NPV?",
                "correct_answer": "about ten",
                "source_quote": REAL_QUOTE,
            },
            CHUNK,
        )
        assert ex is None and reject.reason == "answer_not_numeric"

    def test_a_numeric_exercise_keeps_its_tolerance(self):
        ex, _ = validate_exercise(
            {
                "type": "numeric",
                "prompt": "NPV?",
                "correct_answer": "42.5",
                "tolerance": -0.1,
                "source_quote": REAL_QUOTE,
            },
            CHUNK,
        )
        assert ex["correct_answer"] == "42.5" and ex["tolerance"] == 0.1  # abs()

    def test_a_short_answer_without_a_rubric_is_rejected(self):
        """Phase 4c grades against the rubric; without one there is nothing to grade."""
        ex, reject = validate_exercise(
            {"type": "short", "prompt": "Explain NPV.", "source_quote": REAL_QUOTE}, CHUNK
        )
        assert ex is None and reject.reason == "no_rubric"

    def test_a_rubric_given_as_a_list_is_accepted(self):
        ex, _ = validate_exercise(
            {
                "type": "short",
                "prompt": "Explain NPV.",
                "rubric": ["mentions discounting", "mentions rate"],
                "source_quote": REAL_QUOTE,
            },
            CHUNK,
        )
        assert "discounting" in ex["rubric"]

    def test_an_unknown_exercise_type_is_rejected(self):
        ex, reject = validate_exercise(
            {"type": "essay", "prompt": "Write.", "source_quote": REAL_QUOTE}, CHUNK
        )
        assert ex is None and reject.reason == "unknown_type"

    def test_an_ungrounded_exercise_is_rejected(self):
        ex, reject = validate_exercise(
            self._mcq(source_quote="Invented claim about capital."), CHUNK
        )
        assert ex is None and reject.reason == "quote_not_in_source"


class TestBatch:
    def test_good_and_bad_are_separated(self):
        cards, exercises, rejected = validate_batch(
            [_basic(REAL_QUOTE), _basic("Fabricated sentence about something else entirely.")],
            [
                {
                    "type": "mcq",
                    "prompt": "P",
                    "options": ["a", "b"],
                    "correct_answer": "a",
                    "source_quote": REAL_QUOTE,
                }
            ],
            CHUNK,
        )
        assert len(cards) == 1 and len(exercises) == 1 and len(rejected) == 1

    def test_a_rejection_is_reportable_to_the_student(self):
        _c, _e, rejected = validate_batch(
            [_basic("Fabricated sentence about capital markets.")], [], CHUNK
        )
        as_dict = rejected[0].as_dict()
        assert set(as_dict) == {"kind", "reason", "quote", "detail"}
        assert as_dict["detail"]  # a human-readable reason, not just a code


class TestNormalise:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("  a   b  ", "a b"),
            ("a\nb", "a b"),
            ("“quoted”", '"quoted"'),
            ("en–dash", "en-dash"),
            ("", ""),
            (None, ""),
        ],
    )
    def test_folding(self, raw, expected):
        assert normalise(raw) == expected
