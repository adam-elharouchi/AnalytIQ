"""
tests/unit/test_student_grading.py — code-based grading (spec §8.6, §12).

The spec's required test is "numeric grading accepts answers within tolerance
and rejects those outside it". The subtler half is that it must mark the
*value*, not the typing: a student who writes "$1,250.50" has the right answer.
"""

import pytest

from services.student.grading import (
    DEFAULT_TOLERANCE,
    grade,
    grade_mcq,
    grade_numeric,
    normalise_text,
    parse_number,
)


class TestNumericTolerance:
    @pytest.mark.parametrize(
        "answer,expected,tolerance,correct",
        [
            ("10.0", "10.0", 0.1, True),  # exact
            ("10.05", "10.0", 0.1, True),  # inside
            ("9.95", "10.0", 0.1, True),  # inside, below
            ("10.1", "10.0", 0.1, True),  # exactly on the boundary
            ("10.2", "10.0", 0.1, False),  # outside
            ("9.8", "10.0", 0.1, False),  # outside, below
            ("0", "10.0", 0.1, False),
            ("-5", "-5", 0.0, True),  # zero tolerance still matches exactly
            ("1000000", "1000000", 0.5, True),
        ],
    )
    def test_within_tolerance_is_accepted_outside_is_not(
        self, answer, expected, tolerance, correct
    ):
        assert grade_numeric(answer, expected, tolerance)["correct"] is correct

    def test_a_missing_tolerance_does_not_make_everything_wrong(self):
        """Exact float equality would fail arithmetic the student did right."""
        assert grade_numeric("10.0", "10.0", None)["correct"] is True
        assert grade_numeric("10.0000001", "10.0", None)["correct"] is True
        assert grade_numeric("10.1", "10.0", None)["correct"] is False

    def test_a_negative_tolerance_is_treated_as_its_magnitude(self):
        assert grade_numeric("10.05", "10.0", -0.1)["correct"] is True

    def test_a_near_miss_says_so(self):
        assert "rounding" in grade_numeric("10.15", "10.0", 0.1)["feedback"].lower()

    def test_grading_is_always_attributed_to_code(self):
        assert grade_numeric("10", "10", 0.1)["graded_by"] == "code"


class TestNumbersNotTyping:
    @pytest.mark.parametrize(
        "typed,value",
        [
            ("1250.5", 1250.5),
            ("1,250.50", 1250.5),
            ("$1250.50", 1250.5),
            ("  1250.5  ", 1250.5),
            ("1250.50%", 1250.5),
            ("1.2505e3", 1250.5),
            ("(1250.5)", -1250.5),  # accounting negative
            ("-1250.5", -1250.5),
            ("£1,250.50", 1250.5),
            ("0", 0.0),
        ],
    )
    def test_formatting_is_not_marked(self, typed, value):
        assert parse_number(typed) == pytest.approx(value)

    @pytest.mark.parametrize("typed", ["about ten", "", None, "ten", "--5", "1.2.3", "NaN", "inf"])
    def test_things_that_are_not_numbers_are_rejected(self, typed):
        assert parse_number(typed) is None

    def test_a_non_numeric_answer_is_told_so(self):
        assert "number" in grade_numeric("about ten", "10", 0.1)["feedback"].lower()


class TestBrokenExercisesBlameThemselves:
    def test_a_non_numeric_correct_answer_does_not_fail_the_student(self):
        """The exercise is broken; saying 'wrong' would be a lie."""
        result = grade_numeric("10", "not a number", 0.1)
        assert result["correct"] is False
        assert "could not be marked" in result["feedback"]

    def test_an_unknown_type_is_recorded_unscored(self):
        result = grade({"type": "essay"}, "an answer")
        assert result["score"] is None and result.get("pending") is True


class TestMcq:
    OPTIONS = ["NPV > 0", "NPV < 0", "IRR = 0", "Never"]

    @pytest.mark.parametrize(
        "answer,correct",
        [
            ("NPV > 0", True),
            ("npv > 0", True),
            ("  NPV > 0  ", True),
            ("NPV  >  0", True),
            ("NPV < 0", False),
            ("", False),
            (None, False),
        ],
    )
    def test_matching_is_on_the_option_not_the_whitespace(self, answer, correct):
        assert grade_mcq(answer, "NPV > 0", self.OPTIONS)["correct"] is correct

    def test_no_answer_says_so_rather_than_marking_it_wrong_silently(self):
        assert "No answer" in grade_mcq("", "NPV > 0", self.OPTIONS)["feedback"]

    def test_a_wrong_answer_reveals_the_right_one(self):
        assert "NPV > 0" in grade_mcq("Never", "NPV > 0", self.OPTIONS)["feedback"]


class TestShortAnswersWaitForPhase4c:
    def test_a_short_answer_is_saved_unscored(self):
        """D-011: recorded rather than guessed at, so it is not lost."""
        result = grade({"type": "short", "rubric": "mentions discounting"}, "Some answer")
        assert result["score"] is None
        assert result["graded_by"] is None
        assert result["pending"] is True

    def test_the_student_is_told_it_is_saved_not_marked(self):
        result = grade({"type": "short", "rubric": "r"}, "answer")
        assert "saved" in result["feedback"].lower()


class TestDispatch:
    def test_mcq_routes_to_the_mcq_grader(self):
        result = grade({"type": "mcq", "correct_answer": "a", "options": ["a", "b"]}, "a")
        assert result["correct"] is True and result["graded_by"] == "code"

    def test_numeric_routes_to_the_numeric_grader(self):
        result = grade({"type": "numeric", "correct_answer": "42", "tolerance": 0.5}, "42.2")
        assert result["correct"] is True and result["graded_by"] == "code"

    def test_no_model_is_needed_for_either(self):
        """Both decided in code, which is what makes practice free to run."""
        for exercise, answer in (
            ({"type": "mcq", "correct_answer": "a", "options": ["a", "b"]}, "a"),
            ({"type": "numeric", "correct_answer": "1", "tolerance": 0.1}, "1"),
        ):
            assert grade(exercise, answer)["graded_by"] == "code"


class TestNormaliseText:
    @pytest.mark.parametrize(
        "raw,expected",
        [("  A b  ", "a b"), ("A\nB", "a b"), ("Answer.", "answer"), (None, ""), ("", "")],
    )
    def test_folding(self, raw, expected):
        assert normalise_text(raw) == expected

    def test_default_tolerance_is_small_but_not_zero(self):
        assert 0 < DEFAULT_TOLERANCE < 1e-3
