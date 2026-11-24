"""
Student analytics — the numbers, computed across all students (Phase 6).

Everything this module reports is **an aggregate**. No function returns a
row, a student's text, an email address or a user_id, and that is a
deliberate property rather than a happy accident: this is the one module in
the student stack that reads across accounts, so it is the one place where a
mistake leaks somebody's notes.

Why it reads as the owner
-------------------------
Every other student query goes through `core.student_db.student_cursor`,
which drops to the restricted `student_api` role so Row Level Security
scopes it to one person. That is exactly what analytics must not do — a
platform total scoped to one student is not a total — so this module uses
the ordinary pooled connection, which is the table owner and bypasses RLS.

`services/student/usage.py` already flagged this gap in Phase 2: its
"monthly" figure is per-student for precisely this reason, with a note that
a real total needs the privileged query Phase 6 would add. This is it.

What keeps that safe
--------------------
1. **Only aggregates leave.** Every SELECT here is a count, sum, average or
   ratio. There is no `SELECT *`, no text column, no identifier.
2. **A floor on group sizes.** A "per student" breakdown of three students
   is three students named by their numbers. Anything grouped is suppressed
   below MIN_COHORT so a small pilot cannot be de-anonymised by arithmetic.
3. **Superadmin only**, enforced at the blueprint.
4. **Tests that try to break it.** tests/.../test_analytics_privacy.py walks
   every value this module returns and fails if any is a string that could
   be student content.

Costs
-----
`cost_per_page` is the reason D-007 deferred setting the daily page limit:
the limit was a placeholder until a real number existed. Token counts have
been recorded per job since Phase 2, so the number exists now. Prices are
configuration rather than constants, because they change without warning and
a stale constant would quietly make every figure wrong.
"""

import logging

import config
from core.database import get_db_connection

logger = logging.getLogger(__name__)

#: Smallest group that may be reported separately. Below this, a breakdown
#: stops being a statistic and starts being a list of people.
MIN_COHORT = 5


def _rows(sql, params=None):
    """Run one aggregate query on the owner connection.

    Deliberately not `student_cursor`: that drops to student_api and RLS
    would scope the answer to whoever happens to be signed in, turning every
    platform total into a per-student one. See the module docstring.
    """
    conn = get_db_connection()
    with conn.cursor() as cur:
        cur.execute(sql, params or ())
        return cur.fetchall()


def _one(sql, params=None, default=0):
    rows = _rows(sql, params)
    if not rows or rows[0][0] is None:
        return default
    return rows[0][0]


def _ratio(numerator, denominator):
    """A proportion, or None when there is nothing to divide.

    None rather than 0.0 on purpose: "no data yet" and "zero per cent" are
    different facts, and a dashboard that shows 0% for an empty pilot is
    lying in a way that looks like information.
    """
    if not denominator:
        return None
    return round(numerator / denominator, 4)


# ---------------------------------------------------------------------------
# Cost (spec §5.6, D-007)
# ---------------------------------------------------------------------------


def token_totals(days=30):
    """Tokens in and out across all student jobs in the window."""
    row = _rows(
        """SELECT COALESCE(SUM(tokens_in), 0), COALESCE(SUM(tokens_out), 0),
                  COUNT(*) FILTER (WHERE status = 'done')
             FROM student_jobs
            WHERE created_at >= CURRENT_DATE - %s::interval""",
        (f"{int(days)} days",),
    )[0]
    return {"tokens_in": int(row[0]), "tokens_out": int(row[1]), "jobs_done": int(row[2])}


def estimated_cost(tokens_in, tokens_out):
    """Dollars, from the per-million prices in config.

    Returns None when no price is configured rather than guessing. A cost
    figure derived from a made-up price is worse than no cost figure: it
    would be used to set the page limit.
    """
    price_in = config.GEMINI_PRICE_PER_MTOK_IN
    price_out = config.GEMINI_PRICE_PER_MTOK_OUT
    if not price_in and not price_out:
        return None
    return round(
        (tokens_in / 1_000_000) * (price_in or 0) + (tokens_out / 1_000_000) * (price_out or 0),
        4,
    )


def cost_summary(days=30):
    """What the product costs to run, and what one page costs.

    The per-page number is the one D-007 is waiting on. It is computed from
    pages actually extracted rather than from pages uploaded, because a page
    served from the image-hash cache costs nothing and including it would
    flatter the figure.
    """
    totals = token_totals(days)
    pages = int(
        _one(
            """SELECT COALESCE(SUM(pages_scanned), 0) FROM student_usage_daily
                WHERE date >= CURRENT_DATE - %s::interval""",
            (f"{int(days)} days",),
        )
    )
    cards = int(
        _one(
            """SELECT COUNT(*) FROM student_cards
                WHERE created_at >= CURRENT_DATE - %s::interval""",
            (f"{int(days)} days",),
        )
    )
    solves = int(
        _one(
            """SELECT COUNT(*) FROM student_solutions
                WHERE created_at >= CURRENT_DATE - %s::interval""",
            (f"{int(days)} days",),
        )
    )

    total_cost = estimated_cost(totals["tokens_in"], totals["tokens_out"])

    return {
        "days": days,
        "tokens_in": totals["tokens_in"],
        "tokens_out": totals["tokens_out"],
        "jobs_done": totals["jobs_done"],
        "pages_extracted": pages,
        "cards_generated": cards,
        "solutions": solves,
        "estimated_cost_usd": total_cost,
        "cost_per_page_usd": (
            round(total_cost / pages, 5) if total_cost is not None and pages else None
        ),
        "cost_per_card_usd": (
            round(total_cost / cards, 5) if total_cost is not None and cards else None
        ),
        "cost_per_solution_usd": (
            round(total_cost / solves, 5) if total_cost is not None and solves else None
        ),
        "monthly_run_rate_usd": (
            round(total_cost * (30 / days), 2) if total_cost is not None and days else None
        ),
    }


# ---------------------------------------------------------------------------
# Quality — every one of these is a promise made in an earlier phase
# ---------------------------------------------------------------------------


def generation_quality(days=30):
    """Is generation producing usable items?

    `items_rejected` counts items the Phase 3 grounding check threw away for
    quoting something that is not on the student's page. A rising reject
    rate is a prompt problem, and the whole point of recording it was that
    it should be visible rather than a quiet quality drop.
    """
    row = _rows(
        """SELECT COALESCE(SUM(items_generated), 0), COALESCE(SUM(items_rejected), 0)
             FROM student_jobs
            WHERE type = 'generate' AND created_at >= CURRENT_DATE - %s::interval""",
        (f"{int(days)} days",),
    )[0]
    kept, rejected = int(row[0]), int(row[1])
    return {
        "items_kept": kept,
        "items_rejected": rejected,
        "reject_rate": _ratio(rejected, kept + rejected),
    }


def solve_quality(days=30):
    """Is solve mode verifying, and is the model doing arithmetic it should not?

    `mismatch_rate` is the interesting one. A run of mismatches means the
    prompt is letting the model state computed values, which is the thing
    the whole design is built to prevent — see D-029.
    """
    row = _rows(
        """SELECT COUNT(*),
                  COUNT(*) FILTER (WHERE verified),
                  COUNT(*) FILTER (WHERE mismatch_logged),
                  COALESCE(SUM(steps_total), 0),
                  COALESCE(SUM(steps_verified), 0)
             FROM student_solutions
            WHERE created_at >= CURRENT_DATE - %s::interval""",
        (f"{int(days)} days",),
    )[0]
    total, verified, mismatched, steps, steps_ok = (int(x) for x in row)
    return {
        "solutions": total,
        "verified": verified,
        "verified_rate": _ratio(verified, total),
        "mismatches": mismatched,
        "mismatch_rate": _ratio(mismatched, total),
        "step_verification_rate": _ratio(steps_ok, steps),
    }


def marking_quality(days=30):
    """How often does the marker claim a point it cannot evidence?

    D-033 said this would be "a number we can watch rather than a quiet drop
    in marks". This is that number. A rising rate means the model is
    paraphrasing students instead of quoting them, which costs them marks.
    """
    rows = _rows(
        """SELECT criteria FROM student_attempts
            WHERE criteria IS NOT NULL
              AND created_at >= CURRENT_DATE - %s::interval""",
        (f"{int(days)} days",),
    )
    # Counted in Python rather than in SQL because `criteria` is a JSONB
    # array and the per-element predicate is clearer here than as a lateral
    # join. Only counts leave this function; the text never does.
    points = 0
    unevidenced = 0
    for (criteria,) in rows:
        for entry in criteria or []:
            if not isinstance(entry, dict):
                continue
            points += 1
            if entry.get("claimed_without_evidence"):
                unevidenced += 1
    return {
        "attempts_marked": len(rows),
        "points_assessed": points,
        "points_claimed_without_evidence": unevidenced,
        "ungrounded_rate": _ratio(unevidenced, points),
    }


def provider_reliability(days=30):
    """How often does the primary model fail?

    The fallback chain exists because of the Luxor demo, where one model was
    unavailable. Until Phase 6 nothing reported whether it was ever used:
    `student_jobs` records only the model that *finished* a job, so a
    fallback left no trace. `student_ai_logs` is what makes this answerable.
    """
    rows = _rows(
        """SELECT model, COUNT(*), COALESCE(AVG(latency_ms), 0),
                  COUNT(*) FILTER (WHERE error IS NOT NULL)
             FROM student_ai_logs
            WHERE created_at >= CURRENT_DATE - %s::interval
         GROUP BY model
         ORDER BY COUNT(*) DESC""",
        (f"{int(days)} days",),
    )
    calls = [
        {
            "model": r[0],
            "calls": int(r[1]),
            "avg_latency_ms": int(r[2] or 0),
            "errors": int(r[3]),
        }
        for r in rows
    ]
    total = sum(c["calls"] for c in calls)
    primary = config.GEMINI_STUDENT_MODEL
    on_primary = sum(c["calls"] for c in calls if c["model"] == primary)
    return {
        "by_model": calls,
        "total_calls": total,
        "primary_model": primary,
        "fallback_rate": _ratio(total - on_primary, total),
    }


def learning(days=30):
    """Is anyone actually learning, as opposed to scanning?

    `again_rate` is the share of reviews rated "Again" — the student did not
    recall the card. Too high and the cards are bad or too hard; near zero
    and they are too easy to be worth the time.
    """
    row = _rows(
        """SELECT COUNT(*), COUNT(*) FILTER (WHERE rating = 1),
                  COUNT(DISTINCT user_id)
             FROM student_card_reviews
            WHERE created_at >= CURRENT_DATE - %s::interval""",
        (f"{int(days)} days",),
    )[0]
    reviews, again, reviewers = int(row[0]), int(row[1]), int(row[2])
    return {
        "reviews": reviews,
        "again_rate": _ratio(again, reviews),
        # Suppressed below MIN_COHORT: with three reviewers this is a roster.
        "active_reviewers": reviewers if reviewers >= MIN_COHORT else None,
        "reviewers_suppressed": reviewers < MIN_COHORT and reviewers > 0,
    }


def adoption(days=30):
    """Usage, with small numbers suppressed."""
    actives = int(
        _one(
            """SELECT COUNT(DISTINCT user_id) FROM student_usage_daily
                WHERE date >= CURRENT_DATE - %s::interval""",
            (f"{int(days)} days",),
        )
    )
    sources = int(
        _one(
            """SELECT COUNT(*) FROM student_sources
                WHERE created_at >= CURRENT_DATE - %s::interval""",
            (f"{int(days)} days",),
        )
    )
    return {
        "active_students": actives if actives >= MIN_COHORT else None,
        "students_suppressed": 0 < actives < MIN_COHORT,
        "sources_created": sources,
    }


def overview(days=30):
    """Everything, in one call. What the dashboard renders."""
    return {
        "days": days,
        "cost": cost_summary(days),
        "generation": generation_quality(days),
        "solve": solve_quality(days),
        "marking": marking_quality(days),
        "provider": provider_reliability(days),
        "learning": learning(days),
        "adoption": adoption(days),
        "min_cohort": MIN_COHORT,
    }
