"""
Finance and statistics functions for solve mode (spec §8.5, audit §3.13).

Adam widened Phase 4b to general math, and SymPy carries that. These are the
cases it does *not* carry well: NPV, IRR, regression and the distribution
tables are not symbolic expressions a student would recognise, and writing them
as ones makes both the prompt and the output worse. They are therefore plain
Python functions, named and exposed to the expression parser through
``NAMESPACE``, so a step can say::

    npv(0.1, [-1000, 400, 400, 400])
    irr([-1000, 400, 400, 400])
    linreg([1, 2, 3, 4], [2.1, 3.9, 6.2, 8.1])

Three rules this module follows, all of them for the same reason — these
functions sit behind the "the model never supplies a number" contract in
services/student/solve.py, so they must either be right or refuse:

  * **Arguments are coerced, not trusted.** They arrive from the expression
    parser as SymPy numbers, so every entry point runs them through ``_num``
    and ``_series`` rather than assuming Python floats.
  * **Results are SymPy numbers.** That keeps ``solve._format_value`` uniform:
    it can ask ``is_number`` and render a decimal alongside an exact form
    without special-casing where the value came from.
  * **An undefined answer raises.** A zero-variance regression or an IRR with
    no sign change raises SolveError, which the verifier turns into an
    *unverified step with a reason* rather than a plausible-looking number.
    Returning 0.0 for "there is no answer" is exactly the failure mode this
    whole phase exists to avoid.

No underscores in the public names on purpose: the expression screener in
solve.py rejects underscores outright (they are how attribute-access escapes
start), so a function the parser can reach cannot have one in its name.
"""

import math


class FinanceError(ValueError):
    """A finance function was asked for something that has no answer."""


# ---------------------------------------------------------------------------
# Coercion
# ---------------------------------------------------------------------------


def _num(value, name="argument"):
    """A float from whatever the parser handed us (SymPy number, int, float)."""
    try:
        if hasattr(value, "is_number") and not bool(value.is_number):
            raise FinanceError(f"{name} must be a number, not the symbol {value}")
        return float(value)
    except FinanceError:
        raise
    except (TypeError, ValueError) as exc:
        raise FinanceError(f"{name} must be a number: {exc}") from exc


def _series(values, name="series"):
    """A list of floats from a parsed list literal or a SymPy sequence."""
    if values is None:
        raise FinanceError(f"{name} is missing")
    if hasattr(values, "is_number") and bool(getattr(values, "is_number", False)):
        raise FinanceError(f"{name} must be a list of numbers, not a single number")
    try:
        items = list(values)
    except TypeError as exc:
        raise FinanceError(f"{name} must be a list of numbers: {exc}") from exc
    if not items:
        raise FinanceError(f"{name} is empty")
    return [_num(item, f"{name} entry") for item in items]


def _out(value):
    """Wrap a Python float as a SymPy Float so the formatter stays uniform."""
    import sympy

    if not math.isfinite(value):
        raise FinanceError("the result is not a finite number")
    return sympy.Float(value, 15)


def _pair(*values):
    import sympy

    return sympy.Tuple(*[_out(v) for v in values])


# ---------------------------------------------------------------------------
# Time value of money
# ---------------------------------------------------------------------------


def npv(rate, cashflows):
    """Net present value, first cash flow at t=0.

    The t=0 convention is stated because it is the one people get wrong:
    ``npv(0.1, [-1000, 500, 500])`` discounts 500 by one period and 500 by two,
    and does not discount the -1000 at all.
    """
    r = _num(rate, "rate")
    flows = _series(cashflows, "cash flows")
    if r <= -1:
        raise FinanceError("a discount rate of -100% or lower has no present value")
    return _out(sum(flow / (1.0 + r) ** period for period, flow in enumerate(flows)))


def _npv_raw(r, flows):
    return sum(flow / (1.0 + r) ** period for period, flow in enumerate(flows))


def irr(cashflows):
    """Internal rate of return: the discount rate at which NPV is zero.

    Found by bisection over (-0.999, 10] rather than Newton's method, because
    bisection cannot diverge and cannot land on the wrong root of a
    well-behaved flow. If no sign change exists in that range, there is no IRR
    to report and this raises — a project that never breaks even does not have
    a secret 0% return.
    """
    flows = _series(cashflows, "cash flows")
    if len(flows) < 2:
        raise FinanceError("an IRR needs at least two cash flows")
    if all(flow >= 0 for flow in flows) or all(flow <= 0 for flow in flows):
        raise FinanceError("an IRR needs both a negative and a positive cash flow")

    low, high = -0.999999, 10.0
    try:
        f_low, f_high = _npv_raw(low, flows), _npv_raw(high, flows)
    except (OverflowError, ZeroDivisionError) as exc:
        raise FinanceError(f"the cash flows overflowed while solving for IRR: {exc}") from exc

    if f_low * f_high > 0:
        raise FinanceError(
            "there is no internal rate of return between -100% and 1000% for these cash flows"
        )

    for _ in range(200):
        mid = (low + high) / 2.0
        f_mid = _npv_raw(mid, flows)
        if abs(f_mid) < 1e-12:
            return _out(mid)
        if f_low * f_mid <= 0:
            high = mid
        else:
            low, f_low = mid, f_mid
    return _out((low + high) / 2.0)


def pv(rate, nper, pmtamount=0, fvamount=0):
    """Present value of a level annuity plus a lump sum at the end."""
    r, n = _num(rate, "rate"), _num(nper, "number of periods")
    c, f = _num(pmtamount, "payment"), _num(fvamount, "future value")
    if n < 0:
        raise FinanceError("the number of periods cannot be negative")
    if r == 0:
        return _out(-(c * n + f))
    annuity = c * (1 - (1 + r) ** -n) / r
    return _out(-(annuity + f * (1 + r) ** -n))


def fv(rate, nper, pmtamount=0, pvamount=0):
    """Future value of a level annuity plus a lump sum today."""
    r, n = _num(rate, "rate"), _num(nper, "number of periods")
    c, p = _num(pmtamount, "payment"), _num(pvamount, "present value")
    if n < 0:
        raise FinanceError("the number of periods cannot be negative")
    if r == 0:
        return _out(-(p + c * n))
    return _out(-(p * (1 + r) ** n + c * ((1 + r) ** n - 1) / r))


def pmt(rate, nper, pvamount, fvamount=0):
    """The level payment that amortises `pvamount` over `nper` periods."""
    r, n = _num(rate, "rate"), _num(nper, "number of periods")
    p, f = _num(pvamount, "present value"), _num(fvamount, "future value")
    if n <= 0:
        raise FinanceError("the number of periods must be greater than zero")
    if r == 0:
        return _out(-(p + f) / n)
    return _out(-(p * (1 + r) ** n + f) * r / ((1 + r) ** n - 1))


def compound(principal, rate, years, periods=1):
    """Compound interest with `periods` compoundings a year."""
    p, r = _num(principal, "principal"), _num(rate, "rate")
    t, m = _num(years, "years"), _num(periods, "compoundings per year")
    if m <= 0:
        raise FinanceError("there must be at least one compounding per year")
    return _out(p * (1 + r / m) ** (m * t))


# ---------------------------------------------------------------------------
# Descriptive statistics
# ---------------------------------------------------------------------------


def mean(values):
    xs = _series(values, "values")
    return _out(sum(xs) / len(xs))


def median(values):
    xs = sorted(_series(values, "values"))
    mid = len(xs) // 2
    return _out(xs[mid] if len(xs) % 2 else (xs[mid - 1] + xs[mid]) / 2.0)


def variance(values):
    """Sample variance (n-1), which is what a stats course means by s^2."""
    xs = _series(values, "values")
    if len(xs) < 2:
        raise FinanceError("a sample variance needs at least two values")
    mu = sum(xs) / len(xs)
    return _out(sum((x - mu) ** 2 for x in xs) / (len(xs) - 1))


def stdev(values):
    """Sample standard deviation (n-1)."""
    return _out(math.sqrt(float(variance(values))))


def pvariance(values):
    """Population variance (n)."""
    xs = _series(values, "values")
    mu = sum(xs) / len(xs)
    return _out(sum((x - mu) ** 2 for x in xs) / len(xs))


def pstdev(values):
    """Population standard deviation (n)."""
    return _out(math.sqrt(float(pvariance(values))))


def _xy(xs, ys):
    a, b = _series(xs, "x values"), _series(ys, "y values")
    if len(a) != len(b):
        raise FinanceError(f"x has {len(a)} values and y has {len(b)}; they must match")
    if len(a) < 2:
        raise FinanceError("a regression needs at least two points")
    return a, b


def correl(xs, ys):
    """Pearson correlation coefficient."""
    a, b = _xy(xs, ys)
    mx, my = sum(a) / len(a), sum(b) / len(b)
    sxy = sum((x - mx) * (y - my) for x, y in zip(a, b))
    sxx = sum((x - mx) ** 2 for x in a)
    syy = sum((y - my) ** 2 for y in b)
    if sxx == 0 or syy == 0:
        raise FinanceError("correlation is undefined when x or y never varies")
    return _out(sxy / math.sqrt(sxx * syy))


def linreg(xs, ys):
    """Least-squares line. Returns (slope, intercept, r squared)."""
    a, b = _xy(xs, ys)
    mx, my = sum(a) / len(a), sum(b) / len(b)
    sxx = sum((x - mx) ** 2 for x in a)
    if sxx == 0:
        raise FinanceError("a regression line is undefined when every x is the same")
    slope = sum((x - mx) * (y - my) for x, y in zip(a, b)) / sxx
    intercept = my - slope * mx
    syy = sum((y - my) ** 2 for y in b)
    r2 = (
        1.0
        if syy == 0
        else 1.0 - sum((y - (slope * x + intercept)) ** 2 for x, y in zip(a, b)) / syy
    )
    return _pair(slope, intercept, r2)


# ---------------------------------------------------------------------------
# Probability
# ---------------------------------------------------------------------------


def zscore(x, mu, sigma):
    s = _num(sigma, "standard deviation")
    if s <= 0:
        raise FinanceError("a standard deviation must be greater than zero")
    return _out((_num(x, "x") - _num(mu, "mean")) / s)


def normcdf(z):
    """P(Z <= z) for the standard normal, via erf."""
    return _out(0.5 * (1.0 + math.erf(_num(z, "z") / math.sqrt(2.0))))


def normpdf(z):
    """The standard normal density at z."""
    value = _num(z, "z")
    return _out(math.exp(-0.5 * value * value) / math.sqrt(2.0 * math.pi))


def binompmf(n, k, p):
    """P(exactly k successes in n trials), each with probability p."""
    trials, successes = int(_num(n, "n")), int(_num(k, "k"))
    prob = _num(p, "p")
    if trials < 0 or successes < 0 or successes > trials:
        raise FinanceError("k must be between 0 and n")
    if not 0 <= prob <= 1:
        raise FinanceError("a probability must be between 0 and 1")
    return _out(
        math.comb(trials, successes) * prob**successes * (1 - prob) ** (trials - successes)
    )


# ---------------------------------------------------------------------------
# What the expression parser can reach
# ---------------------------------------------------------------------------

#: Exposed to services/student/solve.py. Names only — no module, no dunders,
#: nothing that is not one of the functions above.
NAMESPACE = {
    "npv": npv,
    "irr": irr,
    "pv": pv,
    "fv": fv,
    "pmt": pmt,
    "compound": compound,
    "mean": mean,
    "median": median,
    "variance": variance,
    "stdev": stdev,
    "pvariance": pvariance,
    "pstdev": pstdev,
    "correl": correl,
    "linreg": linreg,
    "zscore": zscore,
    "normcdf": normcdf,
    "normpdf": normpdf,
    "binompmf": binompmf,
}
