"""
tests/unit/test_student_rubric.py — grounding a mark in the student's words.

The three failure modes of asking a model "is this answer right?" are all
invisible in its output, so each one gets a test written as the attack rather
than as an assertion about the implementation:

  * **sycophancy** — TestSycophancy. A confident, fluent, wrong answer with a
    model that marks everything correct must still score zero, because none of
    its quoted evidence is in the answer.
  * **ungroundedness** — TestUngroundedClaims. A model quoting the rubric back
    at itself, or paraphrasing the student, earns nothing.
  * **inconsistency** — TestDeterminism. The same answer and the same claims
    produce the same score, because the score is a count of verified spans
    rather than a judgement.

If this file ever passes with the grounding check removed, the check was
decoration.
"""

import pytest

from services.student import rubric

POINTS = [
    "States that NPV discounts future cash flows",
    "Mentions the required rate of return",
    "Concludes the project is accepted when NPV is positive",
]

GOOD_ANSWER = (
    "NPV discounts future cash flows back to today using the required rate of "
    "return, and you accept the project when NPV is positive."
)


def claims_all_met(evidence_for):
    return [
        {"point_index": i, "met": True, "evidence": evidence_for(i)} for i in range(len(POINTS))
    ]


class TestSycophancy:
    def test_a_confident_wrong_answer_scores_zero(self):
        """The whole point of the module.

        The answer is fluent, assertive and covers none of the rubric. The
        model marks it 3/3 and quotes plausible-sounding evidence. Every
        quote is absent from the answer, so nothing counts.
        """
        answer = (
            "NPV is clearly the superior capital budgeting technique and I am "
            "confident that this project should be accepted without hesitation."
        )
        result = rubric.apply_claims(
            POINTS,
            answer,
            [
                {"point_index": 0, "met": True, "evidence": "NPV discounts future cash flows"},
                {"point_index": 1, "met": True, "evidence": "the required rate of return"},
                {"point_index": 2, "met": True, "evidence": "accepted when NPV is positive"},
            ],
        )
        assert result["score"] == 0.0
        assert result["correct"] is False
        assert result["ungrounded_claims"] == 3
        assert all(c["claimed_without_evidence"] for c in result["criteria"])

    def test_length_alone_earns_nothing(self):
        answer = "I think " * 200
        result = rubric.apply_claims(
            POINTS, answer, claims_all_met(lambda i: "something about " + POINTS[i])
        )
        assert result["score"] == 0.0

    def test_a_genuinely_good_answer_still_scores_full_marks(self):
        """A grounding check that fails honest work is just as broken."""
        result = rubric.apply_claims(
            POINTS,
            GOOD_ANSWER,
            [
                {"point_index": 0, "met": True, "evidence": "NPV discounts future cash flows"},
                {"point_index": 1, "met": True, "evidence": "using the required rate of return"},
                {"point_index": 2, "met": True, "evidence": "accept the project when NPV is positive"},
            ],
        )
        assert result["score"] == 1.0
        assert result["correct"] is True
        assert result["ungrounded_claims"] == 0


class TestUngroundedClaims:
    def test_quoting_the_rubric_back_earns_nothing(self):
        """The commonest way a marker fools itself."""
        answer = "It brings money back to today's value."
        result = rubric.apply_claims(POINTS, answer, claims_all_met(lambda i: POINTS[i]))
        assert result["score"] == 0.0
        assert result["ungrounded_claims"] == 3

    def test_paraphrasing_the_student_earns_nothing(self):
        answer = "you bring the cash flows back to today"
        result = rubric.apply_claims(
            POINTS,
            answer,
            [{"point_index": 0, "met": True, "evidence": "discounts the cash flows to the present"}],
        )
        assert result["criteria"][0]["met"] is False
        assert result["criteria"][0]["claimed_without_evidence"] is True

    def test_quoting_the_student_exactly_earns_the_point(self):
        answer = "you bring the cash flows back to today"
        result = rubric.apply_claims(
            POINTS,
            answer,
            [{"point_index": 0, "met": True, "evidence": "bring the cash flows back to today"}],
        )
        assert result["criteria"][0]["met"] is True
        assert result["criteria"][0]["evidence"] == "bring the cash flows back to today"

    def test_punctuation_and_whitespace_fold_but_words_do_not(self):
        """Same contract as validate.py: formatting is forgiven, words are not."""
        answer = "You  discount\nthe cash flows — back to today’s value."
        assert rubric.evidence_is_grounded("discount the cash flows - back to today's value", answer)
        assert not rubric.evidence_is_grounded("discount the cashflow back to todays value", answer)

    def test_a_too_short_span_is_not_evidence(self):
        """"the" appears in every answer ever written."""
        assert not rubric.evidence_is_grounded("the", GOOD_ANSWER)
        assert not rubric.evidence_is_grounded("", GOOD_ANSWER)

    def test_a_point_the_model_ignored_counts_as_not_met(self):
        """Silence must not shrink the denominator."""
        result = rubric.apply_claims(
            POINTS,
            GOOD_ANSWER,
            [{"point_index": 0, "met": True, "evidence": "NPV discounts future cash flows"}],
        )
        assert len(result["criteria"]) == 3
        assert result["score"] == pytest.approx(1 / 3, abs=0.001)

    def test_an_invented_point_index_is_discarded(self):
        result = rubric.apply_claims(
            POINTS,
            GOOD_ANSWER,
            [
                {"point_index": 99, "met": True, "evidence": "NPV discounts future cash flows"},
                {"point_index": -1, "met": True, "evidence": "NPV discounts future cash flows"},
            ],
        )
        assert result["score"] == 0.0
        assert len(result["criteria"]) == 3

    def test_a_duplicated_claim_does_not_get_a_second_chance(self):
        """First word on a point, not the most generous one."""
        result = rubric.apply_claims(
            POINTS,
            GOOD_ANSWER,
            [
                {"point_index": 0, "met": False, "evidence": ""},
                {"point_index": 0, "met": True, "evidence": "NPV discounts future cash flows"},
            ],
        )
        assert result["criteria"][0]["met"] is False

    def test_junk_claims_do_not_raise(self):
        result = rubric.apply_claims(POINTS, GOOD_ANSWER, ["nope", None, {"met": True}, 7])
        assert result["score"] == 0.0
        assert len(result["criteria"]) == 3


class TestDeterminism:
    def test_the_same_input_scores_the_same_every_time(self):
        claims = [
            {"point_index": 0, "met": True, "evidence": "NPV discounts future cash flows"},
            {"point_index": 1, "met": True, "evidence": "using the required rate of return"},
        ]
        scores = {rubric.apply_claims(POINTS, GOOD_ANSWER, claims)["score"] for _ in range(5)}
        assert len(scores) == 1


class TestDeterministicPrePass:
    @pytest.mark.parametrize("answer", ["", "   ", "\n\t ", None, "a"])
    def test_an_empty_answer_is_decided_without_an_ai_call(self, answer):
        result = rubric.score_without_ai(answer)
        assert result is not None
        assert result["score"] == 0.0
        assert result["graded_by"] == "code"
        assert result["pending"] is False

    def test_a_real_answer_is_not_decided_here(self):
        assert rubric.score_without_ai("NPV discounts future cash flows") is None


class TestParsePoints:
    def test_structured_points_are_preferred(self):
        assert rubric.parse_points(["One", "Two"], "- Ignored") == ["One", "Two"]

    @pytest.mark.parametrize(
        "text,expected",
        [
            ("- Mentions discounting\n- Names the rate", ["Mentions discounting", "Names the rate"]),
            ("* Mentions discounting\n* Names the rate", ["Mentions discounting", "Names the rate"]),
            ("1. Mentions discounting\n2. Names the rate", ["Mentions discounting", "Names the rate"]),
            ("Mentions discounting; Names the rate", ["Mentions discounting", "Names the rate"]),
            ("One single criterion", ["One single criterion"]),
        ],
    )
    def test_a_prose_rubric_from_before_phase_4c_still_parses(self, text, expected):
        """Every exercise generated before today has a TEXT rubric."""
        assert rubric.parse_points(None, text) == expected

    def test_nothing_at_all_gives_no_points(self):
        assert rubric.parse_points(None, None) == []
        assert rubric.parse_points([], "") == []

    def test_an_absurd_rubric_is_capped(self):
        assert len(rubric.parse_points([f"Point {i}" for i in range(50)], None)) == rubric.MAX_POINTS

    def test_an_unmarkable_question_says_so(self):
        assert rubric.ungraded_reason([]) is not None
        assert rubric.ungraded_reason(["A point"]) is None


class TestFeedback:
    def test_full_marks_says_so_plainly(self):
        result = rubric.apply_claims(
            ["A point about cash flows"],
            "I wrote a point about cash flows here.",
            [{"point_index": 0, "met": True, "evidence": "a point about cash flows"}],
        )
        assert result["feedback"] == "All 1 points covered."

    def test_one_missed_point_is_named(self):
        result = rubric.apply_claims(POINTS, GOOD_ANSWER, [
            {"point_index": 0, "met": True, "evidence": "NPV discounts future cash flows"},
            {"point_index": 1, "met": True, "evidence": "using the required rate of return"},
        ])
        assert "2 of 3" in result["feedback"]
        assert POINTS[2] in result["feedback"]

    def test_several_missed_points_are_counted_not_listed(self):
        """A wall of red text is not feedback."""
        result = rubric.apply_claims(POINTS, GOOD_ANSWER, [])
        assert "0 of 3" in result["feedback"]
        assert "3 points" in result["feedback"]
