"""
tests/unit/test_finance.py — the named finance and statistics functions.

These sit behind the "the model never supplies a number" contract, so the
interesting cases are not the happy paths. They are:

  * **Values checked against an independent source.** An NPV test that asserts
    whatever the function returns is a tautology, so the expected values here
    are computed from the definition in the test itself, or are textbook
    figures.
  * **Refusing rather than inventing.** A zero-variance regression, an IRR with
    no sign change, a negative period count: each must raise, because a
    plausible-looking 0.0 would be laundered into a "verified" step and shown
    to a student as fact. This is the single most important behaviour in the
    module and it is why FinanceError exists.
"""

import math

import pytest

from services.student import finance


def val(x):
    return float(x)


class TestTimeValueOfMoney:
    def test_npv_discounts_from_t_zero(self):
        """The t=0 convention is the one people get wrong, so pin it."""
        flows = [-1000, 400, 400, 400]
        rate = 0.1
        expected = sum(f / (1 + rate) ** t for t, f in enumerate(flows))
        assert val(finance.npv(rate, flows)) == pytest.approx(expected)
        # Concretely: the -1000 is not discounted.
        assert val(finance.npv(0.1, [-1000])) == pytest.approx(-1000)

    def test_npv_at_a_zero_rate_is_the_plain_sum(self):
        assert val(finance.npv(0, [-100, 50, 60])) == pytest.approx(10)

    def test_irr_is_the_rate_where_npv_is_zero(self):
        flows = [-1000, 400, 400, 400]
        rate = val(finance.irr(flows))
        assert val(finance.npv(rate, flows)) == pytest.approx(0, abs=1e-6)

    def test_irr_matches_a_known_textbook_figure(self):
        # A two-period flow has a closed form: -100 now, 121 in two periods
        # breaks even at exactly 10%.
        assert val(finance.irr([-100, 0, 121])) == pytest.approx(0.1, abs=1e-6)

    def test_irr_refuses_when_there_is_no_sign_change(self):
        """A project that never breaks even has no secret 0% return."""
        with pytest.raises(finance.FinanceError):
            finance.irr([-100, -50, -25])
        with pytest.raises(finance.FinanceError):
            finance.irr([100, 50, 25])

    def test_irr_refuses_a_single_cash_flow(self):
        with pytest.raises(finance.FinanceError):
            finance.irr([-100])

    def test_pv_and_fv_are_consistent_with_each_other(self):
        present = val(finance.pv(0.05, 10, 0, 1000))
        assert val(finance.fv(0.05, 10, 0, present)) == pytest.approx(1000, abs=1e-6)

    def test_pmt_amortises_the_loan(self):
        """A payment that amortises a loan leaves nothing outstanding."""
        payment = val(finance.pmt(0.01, 12, 10000))
        # Paying `payment` for 12 periods must have present value -10000.
        assert val(finance.pv(0.01, 12, payment, 0)) == pytest.approx(10000, abs=1e-6)

    def test_a_zero_rate_does_not_divide_by_zero(self):
        assert val(finance.pmt(0, 10, 1000)) == pytest.approx(-100)
        assert val(finance.pv(0, 10, -100, 0)) == pytest.approx(1000)
        assert val(finance.fv(0, 10, -100, 0)) == pytest.approx(1000)

    def test_compound_interest_matches_the_formula(self):
        assert val(finance.compound(1000, 0.06, 5, 12)) == pytest.approx(
            1000 * (1 + 0.06 / 12) ** 60
        )

    def test_nonsense_periods_are_refused(self):
        with pytest.raises(finance.FinanceError):
            finance.pmt(0.05, 0, 1000)
        with pytest.raises(finance.FinanceError):
            finance.pv(0.05, -1, 100)
        with pytest.raises(finance.FinanceError):
            finance.compound(1000, 0.05, 1, 0)

    def test_a_rate_of_minus_one_hundred_percent_is_refused(self):
        with pytest.raises(finance.FinanceError):
            finance.npv(-1, [-100, 50])


class TestStatistics:
    def test_mean_and_median(self):
        assert val(finance.mean([1, 2, 3, 4])) == pytest.approx(2.5)
        assert val(finance.median([1, 2, 3, 4])) == pytest.approx(2.5)
        assert val(finance.median([1, 2, 3])) == pytest.approx(2)

    def test_variance_is_the_sample_definition(self):
        """n-1, which is what a stats course means by s squared."""
        data = [2, 4, 4, 4, 5, 5, 7, 9]
        mu = sum(data) / len(data)
        expected = sum((x - mu) ** 2 for x in data) / (len(data) - 1)
        assert val(finance.variance(data)) == pytest.approx(expected)
        assert val(finance.stdev(data)) == pytest.approx(math.sqrt(expected))

    def test_population_variance_is_available_separately(self):
        data = [2, 4, 4, 4, 5, 5, 7, 9]
        mu = sum(data) / len(data)
        assert val(finance.pvariance(data)) == pytest.approx(
            sum((x - mu) ** 2 for x in data) / len(data)
        )
        assert val(finance.pstdev(data)) == pytest.approx(2.0)

    def test_a_sample_variance_needs_two_values(self):
        with pytest.raises(finance.FinanceError):
            finance.variance([5])

    def test_a_perfect_line_regresses_exactly(self):
        slope, intercept, r2 = finance.linreg([1, 2, 3, 4], [3, 5, 7, 9])
        assert val(slope) == pytest.approx(2)
        assert val(intercept) == pytest.approx(1)
        assert val(r2) == pytest.approx(1)

    def test_correlation_is_one_for_a_rising_line_and_minus_one_for_a_falling_one(self):
        assert val(finance.correl([1, 2, 3], [2, 4, 6])) == pytest.approx(1)
        assert val(finance.correl([1, 2, 3], [6, 4, 2])) == pytest.approx(-1)

    def test_a_regression_on_a_vertical_line_refuses(self):
        """Undefined must raise, not return zero."""
        with pytest.raises(finance.FinanceError):
            finance.linreg([2, 2, 2], [1, 2, 3])
        with pytest.raises(finance.FinanceError):
            finance.correl([2, 2, 2], [1, 2, 3])

    def test_mismatched_series_are_refused_with_the_lengths_named(self):
        with pytest.raises(finance.FinanceError) as exc:
            finance.linreg([1, 2, 3], [1, 2])
        assert "3" in str(exc.value) and "2" in str(exc.value)

    def test_a_regression_needs_two_points(self):
        with pytest.raises(finance.FinanceError):
            finance.linreg([1], [1])


class TestProbability:
    def test_normcdf_at_the_landmarks(self):
        assert val(finance.normcdf(0)) == pytest.approx(0.5)
        assert val(finance.normcdf(1.96)) == pytest.approx(0.975, abs=1e-4)
        assert val(finance.normcdf(-1.96)) == pytest.approx(0.025, abs=1e-4)

    def test_normpdf_at_zero(self):
        assert val(finance.normpdf(0)) == pytest.approx(1 / math.sqrt(2 * math.pi))

    def test_zscore(self):
        assert val(finance.zscore(110, 100, 15)) == pytest.approx(2 / 3)

    def test_a_zero_standard_deviation_is_refused(self):
        with pytest.raises(finance.FinanceError):
            finance.zscore(1, 1, 0)

    def test_binomial_pmf_sums_to_one_over_its_support(self):
        total = sum(val(finance.binompmf(5, k, 0.3)) for k in range(6))
        assert total == pytest.approx(1.0)

    def test_an_impossible_binomial_is_refused(self):
        with pytest.raises(finance.FinanceError):
            finance.binompmf(5, 6, 0.3)
        with pytest.raises(finance.FinanceError):
            finance.binompmf(5, 2, 1.5)


class TestCoercionAndNaming:
    def test_sympy_numbers_are_accepted(self):
        """Arguments arrive from the expression parser, not from Python."""
        import sympy

        assert val(finance.mean([sympy.Integer(2), sympy.Float(4.0)])) == pytest.approx(3)
        assert val(finance.npv(sympy.Rational(1, 10), [-100, 110])) == pytest.approx(0, abs=1e-9)

    def test_a_symbol_is_refused_rather_than_coerced(self):
        import sympy

        with pytest.raises(finance.FinanceError):
            finance.npv(sympy.Symbol("r"), [-100, 50])

    def test_a_single_number_where_a_list_belongs_is_refused(self):
        with pytest.raises(finance.FinanceError):
            finance.mean(5)

    def test_an_empty_series_is_refused(self):
        with pytest.raises(finance.FinanceError):
            finance.mean([])

    def test_no_exposed_name_contains_an_underscore(self):
        """The expression screener rejects underscores outright.

        A function whose name had one would be unreachable from a step, so this
        is a real constraint on the module's public surface and not a style
        preference.
        """
        offenders = [name for name in finance.NAMESPACE if "_" in name]
        assert offenders == []

    def test_every_exposed_name_is_callable(self):
        assert all(callable(fn) for fn in finance.NAMESPACE.values())
