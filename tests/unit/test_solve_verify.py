"""
tests/unit/test_solve_verify.py — the solve-mode verification contract (§8.5).

The two properties this file exists to pin down, because both are the kind that
pass silently when broken:

  1. **An expression from a model is never executed as code.** Parsing
     untrusted text with SymPy is eval-adjacent, and the classic escape needs
     no imports at all — ``x.__class__.__bases__[0].__subclasses__()`` walks
     from a Symbol to anything loaded in the interpreter. TestScreening is the
     regression suite for that, written as attacks rather than as assertions
     about the implementation, so it keeps meaning if the screener is rewritten.

  2. **A hanging expression cannot hold a worker forever.** TestHardTimeout
     runs a genuinely pathological integral against a short deadline and
     checks both that the deadline holds and that the steps which *did*
     finish survive.

Everything else here is about the third outcome: a step the engine could not
check comes back labelled, not silently trusted.
"""

import time

import pytest

from services.student import solve


class TestScreening:
    """Attacks. Each must be refused before anything is evaluated."""

    @pytest.mark.parametrize(
        "attack",
        [
            "__import__('os').system('echo pwned')",
            "x.__class__.__bases__[0].__subclasses__()",
            "(1).__class__.__mro__",
            "().__class__.__base__.__subclasses__()",
            "open('/etc/passwd').read()",
            "eval('1+1')",
            "exec('x=1')",
            "lambda: 1",
            "globals()",
            "locals()",
            "getattr(x, 'foo')",
            "x if True else y",
            "[c for c in ().__class__.__base__.__subclasses__()]",
            "x; y",
            "import os",
            "x.real",
        ],
    )
    def test_an_attack_is_rejected_unevaluated(self, attack):
        with pytest.raises((solve.UnsafeExpression, solve.SolveError)):
            solve.parse_expression(attack)

    def test_the_escape_hatch_does_not_run_even_if_screening_were_bypassed(self, tmp_path):
        """Defence in depth: the parser's namespace cannot reach the filesystem.

        Screening already rejects this string. This test goes around screening
        on purpose, to check that the *second* layer — an empty global_dict —
        also holds, so a future loosening of the character whitelist cannot
        turn straight into code execution.
        """
        marker = tmp_path / "pwned.txt"
        hostile = f"open('{marker}', 'w')"

        from sympy.parsing.sympy_parser import parse_expr, standard_transformations

        with pytest.raises(Exception):
            parse_expr(
                hostile,
                local_dict=solve._safe_namespace(),
                global_dict={},
                transformations=standard_transformations,
            )
        assert not marker.exists(), "the parser reached the filesystem"

    @pytest.mark.parametrize(
        "expression",
        [
            "2 + 2",
            "x**2 - 5*x + 6",
            "solve(x^2 - 4, x)",
            "diff(sin(x)*x, x)",
            "integrate(x**2, (x, 0, 3))",
            "Matrix([[1, 2], [3, 4]])",
            "npv(0.1, [-1000, 400, 400, 400])",
            "3.14159 * 2",
        ],
    )
    def test_real_maths_is_not_caught_by_the_screen(self, expression):
        """A screener that rejects legitimate work is just as broken."""
        assert solve.parse_expression(expression) is not None

    def test_a_decimal_point_is_allowed_but_attribute_access_is_not(self):
        assert solve.screen_expression("3.5 * 2") == "3.5 * 2"
        with pytest.raises(solve.UnsafeExpression):
            solve.screen_expression("x.foo")

    def test_an_overlong_expression_is_refused(self):
        with pytest.raises(solve.UnsafeExpression):
            solve.screen_expression("1+" * 400 + "1")

    def test_an_empty_expression_is_refused(self):
        with pytest.raises(solve.UnsafeExpression):
            solve.screen_expression("   ")


class TestEquationSugar:
    def test_a_plain_equals_becomes_an_equation(self):
        assert solve.normalise_equation("x**2 = 4") == "Eq(x**2, 4)"

    def test_a_comparison_is_left_alone(self):
        for expression in ("x <= 4", "x >= 4", "x == 4", "x != 4"):
            assert solve.normalise_equation(expression) == expression

    def test_an_equation_evaluates(self):
        display, _latex, _numeric = solve._evaluate_one("x**2 - 5*x + 6 = 0")
        assert "Eq" in display


class TestFormatting:
    """What the student actually reads."""

    @pytest.mark.parametrize(
        "expression,expected",
        [
            # An exact form keeps its decimal alongside it, because sqrt(2) on
            # its own does not tell a student how big it is.
            ("sqrt(2)", "sqrt(2) = 1.414213562"),
            ("pi", "pi = 3.141592654"),
            # A value that is already a decimal is rounded in place. Printing
            # "0.0970102574032726 = 0.0970102574" is the same number twice and
            # reads like an equation.
            ("irr([-1000, 400, 400, 400])", "0.0970102574"),
            ("1250.50 * 1", "1250.5"),
            # Exact integers and symbolic results are left alone.
            ("127 * 43", "5461"),
            ("integrate(x**2, (x, 0, 3))", "9"),
            ("diff(x**3, x)", "3*x**2"),
            ("solve(x**2 - 5*x + 6, x)", "[2, 3]"),
        ],
    )
    def test_a_value_is_rendered_the_way_a_student_should_read_it(self, expression, expected):
        display, _latex, _numeric = solve._evaluate_one(expression)
        assert display == expected

    def test_a_latex_form_is_offered_alongside(self):
        _display, latex, _numeric = solve._evaluate_one("sqrt(2)")
        assert latex and "sqrt" in latex.lower()


class TestHardTimeout:
    def test_the_deadline_holds_and_finished_steps_survive(self):
        """A pathological integral must not outlive its budget.

        Step 1 is trivial, step 2 is an integral SymPy will not finish quickly.
        The deadline must hold, step 1's result must still come back, and the
        steps that did not run must be reported rather than dropped.
        """
        expressions = ["2 + 2", "integrate(1/(x**10 + x**3 + 1), x)", "10 * 10"]

        started = time.monotonic()
        results = solve.evaluate_expressions(expressions, timeout_seconds=3)
        elapsed = time.monotonic() - started

        assert elapsed < 15, f"the deadline did not hold: {elapsed:.1f}s"
        assert len(results) == 3
        assert results[0]["ok"] and results[0]["display"] == "4"
        assert results[1]["ok"] is False
        assert "time" in results[1]["reason"].lower()

    def test_a_result_is_returned_for_every_expression(self):
        results = solve.evaluate_expressions(["1+1", "nope nope", "2*3"])
        assert [r["ok"] for r in results] == [True, False, True]

    def test_no_expressions_is_not_an_error(self):
        assert solve.evaluate_expressions([]) == []

    def test_too_many_steps_is_refused(self):
        with pytest.raises(solve.SolveError):
            solve.evaluate_expressions(["1+1"] * (solve.MAX_STEPS + 1))


class TestVerifySolution:
    def test_a_fully_computed_solution_is_verified(self):
        verdict = solve.verify_solution(
            [
                {"explain": "Note the form", "expression": None},
                {"explain": "Factor", "expression": "factor(x**2 - 5*x + 6)"},
                {"explain": "Solve", "expression": "solve(x**2 - 5*x + 6, x)"},
            ],
            ai_answer="x = 2 or x = 3",
        )
        assert verdict["verified"] is True
        assert (verdict["steps_verified"], verdict["steps_total"]) == (2, 2)
        assert verdict["mismatch"] is False
        assert verdict["unverified_reason"] is None

    def test_a_prose_step_does_not_count_against_verification(self):
        """"Read the question" is a legitimate step with nothing to compute."""
        verdict = solve.verify_solution(
            [
                {"explain": "Read the question", "expression": None},
                {"explain": "Add", "expression": "2 + 2"},
            ]
        )
        assert verdict["steps_total"] == 1
        assert verdict["verified"] is True

    def test_the_model_cannot_supply_a_result(self):
        """A `result` the model sent is discarded, not displayed.

        This is the contract. If a model could write its own `result`, every
        other guarantee in this module would be decoration.
        """
        verdict = solve.verify_solution(
            [{"explain": "Multiply", "expression": "127 * 43", "result": "5000"}]
        )
        assert verdict["steps"][0]["result"] == "5461"
        assert verdict["computed_answer"] == "5461"

    def test_a_model_that_lies_about_the_answer_is_corrected_not_believed(self):
        verdict = solve.verify_solution(
            [{"explain": "Multiply", "expression": "127 * 43"}],
            ai_answer="The answer is 5000.",
        )
        assert verdict["verified"] is True
        assert verdict["mismatch"] is True
        assert verdict["computed_answer"] == "5461"
        assert "5000" not in str(verdict["steps"])

    def test_an_uncheckable_step_leaves_the_solution_unverified(self):
        verdict = solve.verify_solution(
            [
                {"explain": "Simplify", "expression": "2 + 2"},
                {"explain": "Hand-wave", "expression": "obviously four"},
            ]
        )
        assert verdict["verified"] is False
        assert (verdict["steps_verified"], verdict["steps_total"]) == (1, 2)
        assert verdict["unverified_reason"].startswith("step 2:")
        assert verdict["steps"][1]["verified"] is False
        assert verdict["steps"][1]["reason"]

    def test_an_injected_step_is_unverified_rather_than_executed(self):
        verdict = solve.verify_solution(
            [{"explain": "Compute", "expression": "__import__('os').system('echo pwned')"}]
        )
        assert verdict["verified"] is False
        assert verdict["unverified_reason"].startswith("step 1:")

    def test_a_solution_with_nothing_computable_is_not_verified(self):
        verdict = solve.verify_solution([{"explain": "Think about it", "expression": None}])
        assert verdict["verified"] is False
        assert verdict["steps_total"] == 0
        assert verdict["unverified_reason"]

    def test_no_steps_at_all_is_not_verified(self):
        verdict = solve.verify_solution([])
        assert verdict["verified"] is False
        assert verdict["steps"] == []

    def test_more_steps_than_the_cap_are_truncated_not_rejected(self):
        verdict = solve.verify_solution(
            [{"explain": f"Step {i}", "expression": "1+1"} for i in range(solve.MAX_STEPS + 5)]
        )
        assert verdict["steps_total"] == solve.MAX_STEPS


class TestAnswerComparison:
    """The comparison decides whether to show a note, never which value."""

    @pytest.mark.parametrize(
        "expression,claimed,expect_mismatch",
        [
            ("solve(x**2 - 5*x + 6, x)", "x = 2 or x = 3", False),
            ("solve(x**2 - 5*x + 6, x)", "x = 2 or x = 7", True),
            ("irr([-1000, 400, 400, 400])", "about 9.7%", False),
            ("irr([-1000, 400, 400, 400])", "about 25%", True),
            ("npv(0.1, [-1000, 400, 400, 400])", "-5.26", False),
            ("1250.50 * 1", "$1,250.50", False),
            ("127 * 43", "The answer is 5000.", True),
            ("diff(x**3, x)", "3*x**2", False),
        ],
    )
    def test_the_comparison_is_right_on_the_shapes_that_occur(
        self, expression, claimed, expect_mismatch
    ):
        verdict = solve.verify_solution(
            [{"explain": "Compute", "expression": expression}], ai_answer=claimed
        )
        assert verdict["mismatch"] is expect_mismatch

    def test_a_percentage_is_read_as_a_decimal_too(self):
        """9.7% means 0.097, which is a convention, not a loose tolerance."""
        assert solve.answers_agree("0.097", 0.097, "9.7%") is True
        assert solve.answers_agree("0.097", 0.097, "9.7") is False

    def test_no_claimed_answer_is_not_a_mismatch_claim(self):
        assert solve.answers_agree("4", 4.0, "") is False
        assert solve.answers_agree("4", 4.0, None) is False

    def test_a_mismatch_is_only_reported_for_a_verified_solution(self):
        """An unverified solution has no computed answer to disagree with.

        Reporting "the AI was corrected" next to a solution the engine could
        not check would be claiming an authority this module does not have.
        """
        verdict = solve.verify_solution(
            [{"explain": "Nonsense", "expression": "obviously four"}], ai_answer="4"
        )
        assert verdict["verified"] is False
        assert verdict["mismatch"] is False
