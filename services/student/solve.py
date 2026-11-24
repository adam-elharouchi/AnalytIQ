"""
Solve-mode verification for AnalytIQ Mobile (spec §8.5, Phase 4b).

The whole point of this module is one rule:

    **The model never supplies a number.**

It is asked for steps of the form ``{"explain": ..., "expression": ...}``. It
supplies the prose and the expression; *this* module computes the value and
writes it into the step. A model that insists "therefore x = 7" cannot put 7
into a solution, because there is no field for it to put 7 into — the only path
from an expression to a displayed number runs through SymPy.

That makes the outcome one of three things, all of them honest:

    verified            every expression evaluated, and the computed final
                        answer agrees with the model's prose answer
    verified, corrected every expression evaluated, the model's prose answer
                        disagreed, and the computed value is shown instead
                        (``mismatch_logged``)
    unverified          at least one expression could not be evaluated. The
                        solution is still shown, with the specific step marked
                        and a reason a student can read. ``verified`` stays
                        false. This is the case a chatbot silently gets wrong.

Two safety properties, both load-bearing, both tested:

  * **Parsing model output is eval-adjacent.** ``sympify`` on an untrusted
    string is remote code execution waiting to happen, and the usual escape
    does not even need imports — ``x.__class__.__bases__[0].__subclasses__()``
    walks from a Symbol to anything in the interpreter. So an expression is
    screened against a character and keyword whitelist *before* it is parsed
    (attribute access and underscores are rejected outright), and then parsed
    with ``global_dict={}`` so names resolve only from an explicit whitelist.

  * **SymPy hangs.** Some integrals never finish. Evaluation therefore happens
    in a child process with a hard wall-clock deadline, killed with SIGKILL if
    it overruns; the parent keeps whatever steps finished and marks the rest
    timed out. ``signal.alarm`` was the alternative and is not reliable inside
    a Celery worker, which is not the main thread.

SymPy is imported lazily, inside the child and inside the parser, so neither
the frozen professor app nor the rest of the student app pays ~40MB and a
second of import time at boot for a feature most requests never touch.
"""

import contextlib
import logging
import multiprocessing
import os
import re
import sys
import time

import config

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

#: Longest expression we will even look at. Real steps are short; a 10k-char
#: "expression" is a model that has lost the thread, or an attack.
MAX_EXPRESSION_CHARS = 500

#: Most steps we will evaluate in one solution.
MAX_STEPS = 20

#: Wall-clock budget for the whole solution, across every step. One deadline
#: for the batch rather than per step: a child process costs ~100ms to start,
#: so starting twenty of them would dominate the actual maths.
DEFAULT_TOTAL_TIMEOUT_SECONDS = 20.0

#: Relative tolerance when deciding whether the model's prose answer agrees
#: with the computed one. Deliberately loose (0.1%), because the model writes
#: "about 9.7%" where the engine computes 0.0970102574 and a strict comparison
#: would flag that as a disagreement on nearly every solve, making the
#: "we corrected this" note meaningless through sheer frequency.
#:
#: Loose is safe *here specifically*: this comparison decides whether to show
#: a note, never which number to show. The number on screen is always the
#: computed one, so a false "agrees" hides a note; it cannot display a wrong
#: value. A false "disagrees" shows a note next to a correct number. Neither
#: direction can put the model's arithmetic in front of a student.
NUMERIC_RELATIVE_TOLERANCE = 1e-3


class SolveError(RuntimeError):
    """A solve could not be attempted at all (as opposed to not verifying)."""


class UnsafeExpression(ValueError):
    """An expression was rejected before parsing. Never evaluated."""


# ---------------------------------------------------------------------------
# Screening — runs before any parsing, in the parent process
# ---------------------------------------------------------------------------

# Everything an expression may contain. Note what is absent: underscore (no
# dunders, no private attributes), quotes (no string literals), colon and
# semicolon (no slices, no statement sequences), braces (no dict/set
# comprehensions), backslash, @, $, #, %, & and |.
_ALLOWED_CHARS = set(
    "abcdefghijklmnopqrstuvwxyz" "ABCDEFGHIJKLMNOPQRSTUVWXYZ" "0123456789" " \t+-*/^()[],.<>=!"
)

# A dot is a decimal point and nothing else. Anything else is attribute access,
# which is the one construct that turns a parsed Symbol into an escape route.
_BARE_DOT = re.compile(r"(?<!\d)\.|\.(?!\d)")

# Python keywords and names that must never appear, even though an empty
# global_dict would turn most of them into harmless Symbols. `lambda` is the
# one that genuinely matters: it is syntax, not a name, so an empty namespace
# does not neutralise it.
_FORBIDDEN_WORDS = frozenset(
    {
        "lambda",
        "import",
        "exec",
        "eval",
        "compile",
        "open",
        "globals",
        "locals",
        "vars",
        "dir",
        "getattr",
        "setattr",
        "delattr",
        "input",
        "breakpoint",
        "memoryview",
        "bytearray",
        "class",
        "def",
        "for",
        "while",
        "if",
        "else",
        "yield",
        "await",
        "async",
        "with",
        "as",
        "from",
        "return",
        "assert",
        "del",
        "pass",
        "raise",
        "try",
        "except",
        "finally",
        "global",
        "nonlocal",
    }
)

_WORD = re.compile(r"[A-Za-z]+")


def screen_expression(text):
    """Raise UnsafeExpression unless `text` is safe to hand to the parser.

    Deliberately strict and deliberately dumb: a whitelist of characters, no
    attribute access, no underscores, no keywords, bounded length. Anything
    clever belongs on the other side of this function, not in it.

    Returns the stripped expression on success.
    """
    if not isinstance(text, str):
        raise UnsafeExpression("expression is not a string")

    expr = text.strip()
    if not expr:
        raise UnsafeExpression("expression is empty")
    if len(expr) > MAX_EXPRESSION_CHARS:
        raise UnsafeExpression(f"expression is longer than {MAX_EXPRESSION_CHARS} characters")

    bad = sorted({ch for ch in expr if ch not in _ALLOWED_CHARS})
    if bad:
        shown = " ".join(repr(ch) for ch in bad[:5])
        raise UnsafeExpression(f"expression contains characters that are not allowed: {shown}")

    if _BARE_DOT.search(expr):
        raise UnsafeExpression("expression contains attribute access, which is not allowed")

    for word in _WORD.findall(expr):
        if word.lower() in _FORBIDDEN_WORDS:
            raise UnsafeExpression(f"expression contains the reserved word {word!r}")

    return expr


_SINGLE_EQUALS = re.compile(r"(?<![<>=!])=(?!=)")


def normalise_equation(expr):
    """Turn ``lhs = rhs`` into ``Eq(lhs, rhs)``.

    A model writes ``x**2 - 5*x + 6 = 0`` because that is how the maths is
    written. As Python that is a syntax error, so rather than demanding the
    model never do it, the common case is rewritten here. Only a single
    top-level ``=`` is handled; anything else is left alone and will fail to
    parse, which is the correct outcome.
    """
    parts = _SINGLE_EQUALS.split(expr)
    if len(parts) != 2:
        return expr
    left, right = parts[0].strip(), parts[1].strip()
    if not left or not right:
        return expr
    return f"Eq({left}, {right})"


# ---------------------------------------------------------------------------
# The whitelist the parser resolves names against
# ---------------------------------------------------------------------------


def _safe_namespace():
    """The only names an expression can reach. Built on first use.

    ``parse_expr`` is given this as ``local_dict`` together with an empty
    ``global_dict``, which is what stops ``from sympy import *`` happening
    behind our back and makes the whitelist actually exhaustive. Any name not
    here becomes a Symbol, which is what we want for ``x``, ``theta`` and
    friends.
    """
    import sympy

    from services.student import finance

    allowed = {
        # Names the *parser* emits, not names a student types. With
        # global_dict={} these are not implicitly available, and without them
        # the auto_symbol / auto_number transformations generate code that
        # cannot run: `x` becomes `Symbol('x')`, `3` becomes `Integer(3)`.
        # Leaving them out silently breaks every expression with a variable
        # in it while arithmetic keeps working, which is a confusing way to
        # fail. They are harmless to expose.
        "Symbol": sympy.Symbol,
        "Function": sympy.Function,
        "Tuple": sympy.Tuple,
        # Algebra and calculus
        "solve": sympy.solve,
        "solveset": sympy.solveset,
        "linsolve": sympy.linsolve,
        "nsolve": sympy.nsolve,
        "roots": sympy.roots,
        "simplify": sympy.simplify,
        "expand": sympy.expand,
        "factor": sympy.factor,
        "cancel": sympy.cancel,
        "apart": sympy.apart,
        "together": sympy.together,
        "collect": sympy.collect,
        "diff": sympy.diff,
        "integrate": sympy.integrate,
        "limit": sympy.limit,
        "series": sympy.series,
        "summation": sympy.summation,
        "Sum": sympy.Sum,
        "Product": sympy.Product,
        "Derivative": sympy.Derivative,
        "Integral": sympy.Integral,
        "dsolve": sympy.dsolve,
        "degree": sympy.degree,
        "Poly": sympy.Poly,
        "trigsimp": sympy.trigsimp,
        "radsimp": sympy.radsimp,
        "powsimp": sympy.powsimp,
        "logcombine": sympy.logcombine,
        "nsimplify": sympy.nsimplify,
        "Eq": sympy.Eq,
        "N": sympy.N,
        # Arithmetic
        "sqrt": sympy.sqrt,
        "cbrt": sympy.cbrt,
        "root": sympy.root,
        "exp": sympy.exp,
        "log": sympy.log,
        "ln": sympy.log,
        "Abs": sympy.Abs,
        "sign": sympy.sign,
        "floor": sympy.floor,
        "ceiling": sympy.ceiling,
        "Mod": sympy.Mod,
        "gcd": sympy.gcd,
        "lcm": sympy.lcm,
        "factorial": sympy.factorial,
        "binomial": sympy.binomial,
        "Rational": sympy.Rational,
        "Integer": sympy.Integer,
        "Float": sympy.Float,
        "Max": sympy.Max,
        "Min": sympy.Min,
        "re": sympy.re,
        "im": sympy.im,
        "conjugate": sympy.conjugate,
        # Trigonometry
        "sin": sympy.sin,
        "cos": sympy.cos,
        "tan": sympy.tan,
        "cot": sympy.cot,
        "sec": sympy.sec,
        "csc": sympy.csc,
        "asin": sympy.asin,
        "acos": sympy.acos,
        "atan": sympy.atan,
        "atan2": sympy.atan2,
        "sinh": sympy.sinh,
        "cosh": sympy.cosh,
        "tanh": sympy.tanh,
        # Linear algebra
        "Matrix": sympy.Matrix,
        "det": sympy.det,
        "eye": sympy.eye,
        "zeros": sympy.zeros,
        "transpose": sympy.transpose,
        # Constants
        "pi": sympy.pi,
        "E": sympy.E,
        "I": sympy.I,
        "oo": sympy.oo,
        "nan": sympy.nan,
    }
    # Finance is deliberately *not* SymPy (§3.13): NPV, IRR and regression are
    # the cases where a symbolic expression is the wrong tool. They are plain
    # Python functions, exposed here so a step can call them by name.
    allowed.update(finance.NAMESPACE)
    return allowed


def parse_expression(text):
    """Screen, normalise and parse one expression. Returns a SymPy object.

    Raises UnsafeExpression if screening rejects it, SolveError if SymPy
    cannot parse it. Safe to call in the parent process: screening happens
    first, and parsing with an empty global_dict cannot reach the interpreter.
    """
    from sympy.parsing.sympy_parser import (
        convert_xor,
        parse_expr,
        standard_transformations,
    )

    expr = normalise_equation(screen_expression(text))

    # convert_xor makes `x^2` mean exponentiation rather than bitwise XOR,
    # which is how every student and every model writes it. Implicit
    # multiplication is *not* enabled: `2x` is ambiguous and the prompt asks
    # for `2*x`.
    transformations = standard_transformations + (convert_xor,)

    try:
        return parse_expr(
            expr,
            local_dict=_safe_namespace(),
            global_dict={},
            transformations=transformations,
            evaluate=True,
        )
    except UnsafeExpression:
        raise
    except Exception as exc:
        # A finance function that refuses (no IRR in range, zero variance)
        # raises *during* evaluation, which happens inside parse_expr. Its
        # message is written for a student, so pass it through rather than
        # burying it under "could not parse".
        from services.student.finance import FinanceError

        if isinstance(exc, FinanceError):
            raise SolveError(str(exc)) from exc
        raise SolveError(f"could not parse {expr!r}: {exc}") from exc


# ---------------------------------------------------------------------------
# Evaluation, in a child process with a hard deadline
# ---------------------------------------------------------------------------


def _is_plain_number(text):
    """Is this rendering already just a decimal, with no exact form to keep?"""
    try:
        float(text)
        return True
    except (TypeError, ValueError):
        return False


def _format_value(value):
    """Render a computed value for display, with a LaTeX form beside it."""
    import sympy

    try:
        latex = sympy.latex(value)
    except Exception:  # pragma: no cover - latex() is very forgiving
        latex = None

    text = str(value)

    # A number is more useful to a student as a decimal than as `sqrt(2)/2`,
    # so an exact form gets its decimal alongside it. A value that is *already*
    # a decimal does not: "0.0970102574032726 = 0.0970102574" is the same
    # number printed twice and reads like an equation. It gets rounded in
    # place instead, because sixteen significant figures on an interest rate
    # is noise either way.
    numeric = None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            numeric = float(value)
        elif getattr(value, "is_number", False):
            numeric = float(sympy.N(value, 15))

        if numeric is not None:
            rounded = f"{numeric:.10g}"
            if _is_plain_number(text):
                text = rounded
            elif rounded != text:
                text = f"{text} = {rounded}"
    except (TypeError, ValueError, OverflowError):
        numeric = None

    return text, latex, numeric


def _evaluate_one(text):
    """Parse and evaluate one expression. Returns (display, latex, numeric)."""
    value = parse_expression(text)
    try:
        # doit() resolves an unevaluated Integral/Sum/Derivative; harmless on
        # anything else.
        if hasattr(value, "doit"):
            value = value.doit()
    except Exception as exc:
        raise SolveError(f"could not evaluate: {exc}") from exc
    return _format_value(value)


def _child(conn, expressions):
    """Evaluate every expression, streaming each result back as it lands.

    Streaming rather than returning a list at the end is what makes a timeout
    survivable: if step 5 of 6 hangs, the parent still has steps 1-4.

    Ends with ``os._exit`` on purpose. This process was forked from a Flask or
    Celery process that holds a psycopg2 connection pool, and a normal
    interpreter shutdown would run atexit handlers that close those sockets —
    sockets the *parent* is still using. os._exit skips all of that.
    """
    code = 0
    try:
        for index, text in enumerate(expressions):
            try:
                display, latex, numeric = _evaluate_one(text)
                conn.send(("ok", index, {"display": display, "latex": latex, "numeric": numeric}))
            except (UnsafeExpression, SolveError) as exc:
                conn.send(("err", index, str(exc)))
            except RecursionError:
                conn.send(("err", index, "the expression was too deeply nested to evaluate"))
            except Exception as exc:  # noqa: BLE001 - a child must never die silently
                conn.send(("err", index, f"unexpected error: {type(exc).__name__}: {exc}"))
        conn.send(("done", None, None))
    except Exception:  # pragma: no cover - the pipe broke; parent will time out
        code = 1
    finally:
        # Nothing here may stop us reaching os._exit. If the pipe is already
        # broken, closing it raises and there is nothing useful to do about
        # it — the parent's deadline covers that case — but skipping the
        # exit would run interpreter shutdown in a forked child, which is the
        # one outcome this function exists to avoid.
        with contextlib.suppress(OSError):
            conn.close()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(code)


def _context():
    """Prefer fork: spawn would re-import SymPy per solve (~1s of pure waste).

    Falls back to the platform default where fork does not exist, so this
    module still works off Linux even though production is Linux.
    """
    try:
        return multiprocessing.get_context("fork")
    except ValueError:  # pragma: no cover - Windows / some macOS configs
        return multiprocessing.get_context()


def evaluate_expressions(expressions, timeout_seconds=None):
    """Evaluate expressions in a child process under a hard deadline.

    Returns a list the same length as `expressions`, each entry either
    ``{"ok": True, "display": ..., "latex": ..., "numeric": ...}`` or
    ``{"ok": False, "reason": "..."}``.

    Never raises for a bad expression — a failure is a result, because an
    unverifiable step is a legitimate outcome that the student gets told
    about rather than an error that loses their work.
    """
    expressions = list(expressions or [])
    if not expressions:
        return []
    if len(expressions) > MAX_STEPS:
        raise SolveError(f"a solution may not have more than {MAX_STEPS} computed steps")

    budget = timeout_seconds or getattr(
        config, "STUDENT_SOLVE_TIMEOUT_SECONDS", DEFAULT_TOTAL_TIMEOUT_SECONDS
    )
    budget = max(1.0, float(budget))

    results = [None] * len(expressions)
    ctx = _context()
    parent_conn, child_conn = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_child, args=(child_conn, expressions), daemon=True)

    started = time.monotonic()
    process.start()
    child_conn.close()  # the parent must not hold the write end, or poll() never ends

    timed_out = False
    try:
        while True:
            remaining = budget - (time.monotonic() - started)
            if remaining <= 0:
                timed_out = True
                break
            if not parent_conn.poll(remaining):
                timed_out = True
                break
            try:
                kind, index, payload = parent_conn.recv()
            except EOFError:
                break
            if kind == "done":
                break
            if kind == "ok":
                results[index] = {"ok": True, **payload}
            else:
                results[index] = {"ok": False, "reason": payload}
    finally:
        parent_conn.close()
        if process.is_alive():
            process.kill()  # SIGKILL: SymPy is pure Python, so this always lands
        process.join(timeout=5)

    if timed_out:
        logger.warning(
            "Solve evaluation hit its %.1fs deadline after %d/%d steps",
            budget,
            sum(1 for r in results if r is not None),
            len(results),
        )

    reason = (
        f"the engine ran out of time after {budget:.0f} seconds"
        if timed_out
        else "the engine stopped before reaching this step"
    )
    return [r if r is not None else {"ok": False, "reason": reason} for r in results]


# ---------------------------------------------------------------------------
# Comparing the computed answer with the model's prose answer
# ---------------------------------------------------------------------------

# A number, optionally followed by a percent sign. Thousands separators are
# stripped first, so "$1,250.50" reads as 1250.50 rather than as 1 and 250.50.
_NUMBER = re.compile(r"(-?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\s*(%?)")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")


def _numbers_in(text):
    """Every number in `text`, each expanded to the values it could mean.

    A percentage is the one unit conversion worth doing here: a model writes
    "about 9.7%" where the engine computes 0.097, and treating that as a
    disagreement would fire the "we corrected this" note on essentially every
    rate problem — the exact noise that makes a warning stop meaning anything.
    So "9.7%" contributes both 9.7 and 0.097, and a bare 9.7 contributes only
    itself. This is a stated convention, not a general tolerance for being out
    by a factor of 100.
    """
    out = []
    for raw, percent in _NUMBER.findall(_THOUSANDS.sub("", text or "")):
        try:
            value = float(raw)
        except ValueError:  # pragma: no cover - the regex guarantees float()
            continue
        out.append(value)
        if percent:
            out.append(value / 100.0)
    return out


def _close(a, b):
    scale = max(abs(a), abs(b), 1.0)
    return abs(a - b) <= NUMERIC_RELATIVE_TOLERANCE * scale


def answers_agree(computed_display, computed_numeric, ai_answer):
    """Does the model's prose answer match what the engine computed?

    Honest about its own limits. The model's answer is free text — "x = 2 or
    x = 3", "about 12.4%", "$1,250.50" — and parsing that into a mathematical
    object reliably is a harder problem than the one this module is solving.
    So the comparison is three deliberately shallow rules, in order:

      1. the engine produced a single number: the model's text must contain a
         number close to it;
      2. the engine produced something with numbers in it but not a single
         number (a solution set like ``[2, 3]``, a matrix, a tuple): every one
         of those numbers must appear in the model's text. This is the case
         that makes ``solve()`` work, where rule 1 does not apply because
         ``[2, 3]`` is not a number;
      3. neither: the two strings must match once whitespace and case are
         folded. Symbolic answers land here.

    Shallow in the safe direction, and worth being explicit about why that is
    acceptable: this function decides whether to show a note, never which
    number to show. The number on screen is always the computed one. A false
    "agrees" therefore hides a note next to a correct value, and a false
    "disagrees" shows a note next to a correct value. Neither outcome can put
    the model's own arithmetic in front of a student.
    """
    claimed = (ai_answer or "").strip()
    if not claimed:
        return False

    claimed_numbers = _numbers_in(claimed)

    if computed_numeric is not None:
        return any(_close(computed_numeric, n) for n in claimed_numbers)

    computed_numbers = _numbers_in(computed_display)
    if computed_numbers:
        if not claimed_numbers:
            return False
        return all(
            any(_close(wanted, found) for found in claimed_numbers) for wanted in computed_numbers
        )

    def fold(text):
        return re.sub(r"\s+", "", (text or "")).lower()

    return bool(computed_display) and fold(computed_display) == fold(claimed)


# ---------------------------------------------------------------------------
# The entry point the worker calls
# ---------------------------------------------------------------------------


def verify_solution(steps, ai_answer=None, timeout_seconds=None):
    """Turn the model's proposed steps into a verified solution.

    `steps` is the model's list of ``{"explain": ..., "expression": ...}``.
    A step with no expression is kept as prose and does not count towards
    verification — some steps really are just "read the question".

    Returns a dict ready for student_solutions:

        steps            the same steps, each with `result`, `latex`,
                         `verified` and (when it failed) `reason`
        computed_answer  the last successfully computed value
        verified         True only when every expression evaluated
        steps_total      how many steps had an expression
        steps_verified   how many of those computed
        unverified_reason  one human-readable phrase, or None
        mismatch         True when the model's prose answer disagreed
        method           'sympy'
    """
    steps = list(steps or [])
    if len(steps) > MAX_STEPS:
        steps = steps[:MAX_STEPS]

    indexed = []  # (position in steps, expression)
    for position, step in enumerate(steps):
        expression = (step or {}).get("expression")
        if isinstance(expression, str) and expression.strip():
            indexed.append((position, expression.strip()))

    evaluated = evaluate_expressions([e for _, e in indexed], timeout_seconds=timeout_seconds)

    out_steps = []
    for position, step in enumerate(steps):
        step = dict(step or {})
        step["explain"] = str(step.get("explain") or "").strip()
        expression = step.get("expression")
        step["expression"] = expression.strip() if isinstance(expression, str) else None
        step.pop("result", None)  # whatever the model put here is not evidence
        out_steps.append(step)

    first_failure = None
    computed_display = None
    computed_numeric = None
    verified_count = 0

    for (position, _expression), result in zip(indexed, evaluated):
        step = out_steps[position]
        if result.get("ok"):
            step["result"] = result.get("display")
            step["latex"] = result.get("latex")
            step["verified"] = True
            verified_count += 1
            computed_display = result.get("display")
            if result.get("numeric") is not None:
                computed_numeric = result.get("numeric")
            else:
                computed_numeric = None
        else:
            step["result"] = None
            step["latex"] = None
            step["verified"] = False
            step["reason"] = result.get("reason")
            if first_failure is None:
                first_failure = (position + 1, result.get("reason"))

    total = len(indexed)
    verified = total > 0 and verified_count == total

    if total == 0:
        unverified_reason = "this solution has no step the engine could compute"
    elif first_failure is not None:
        unverified_reason = f"step {first_failure[0]}: {first_failure[1]}"
    else:
        unverified_reason = None

    mismatch = False
    if verified and ai_answer:
        mismatch = not answers_agree(computed_display, computed_numeric, ai_answer)

    return {
        "steps": out_steps,
        "computed_answer": computed_display,
        "verified": verified,
        "steps_total": total,
        "steps_verified": verified_count,
        "unverified_reason": unverified_reason,
        "mismatch": mismatch,
        "method": "sympy",
    }
