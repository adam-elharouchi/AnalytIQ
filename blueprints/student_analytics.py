"""
Student Analytics Blueprint — /api/v1/admin/student-analytics/*

The numbers behind AnalytIQ Mobile, for the person running it. Superadmin
only, and aggregates only.

This is the one part of the student product that deliberately reads across
accounts, so it is kept in its own module rather than added to
blueprints/student.py. That file's contract — stated at the top of it — is
that **every query goes through `student_cursor`** and is therefore scoped
by Row Level Security to one person. Putting a cross-account read in there
would make that sentence false, and the next person to add a route would
have no way to tell which rule applied.

What protects the data, in order of how much each is worth:

  1. Nothing row-shaped is ever selected. services/student/analytics.py
     returns counts, sums and ratios; there is no endpoint here that could
     return a student's text because there is no function underneath it
     that reads any.
  2. Small groups are suppressed by the service layer, so a three-student
     pilot cannot be turned into a roster by arithmetic.
  3. @require_super_admin on every route.
  4. tests/integration/test_analytics_privacy.py walks every value these
     endpoints return and fails on anything that looks like content.
"""

import logging

from flask import Blueprint, jsonify, request

from core.auth import require_auth, require_super_admin
from core.extensions import rate_limit
from services.student import analytics

logger = logging.getLogger(__name__)
bp = Blueprint("student_analytics", __name__)

API = "/api/v1/admin/student-analytics"

#: Longest window anyone can ask for. Not a privacy control — it stops a
#: casual ?days=100000 from sequential-scanning every table on a shared
#: database.
MAX_DAYS = 365


def _days():
    """The requested window, clamped. Defaults to 30."""
    try:
        days = int(request.args.get("days", 30))
    except (TypeError, ValueError):
        return 30
    return max(1, min(days, MAX_DAYS))


@bp.route(f"{API}/overview", methods=["GET"])
@require_auth
@require_super_admin
@rate_limit("120 per hour")
def overview():
    """Everything the dashboard renders, in one call."""
    return jsonify(analytics.overview(_days())), 200


@bp.route(f"{API}/cost", methods=["GET"])
@require_auth
@require_super_admin
@rate_limit("120 per hour")
def cost():
    """What the product costs, and what one page costs.

    `cost_per_page_usd` is the figure D-007 deferred the daily page limit
    on. It is null until GEMINI_PRICE_PER_MTOK_IN/OUT are configured —
    deliberately, because a cost derived from a guessed price would be used
    to set a real limit.
    """
    return jsonify(analytics.cost_summary(_days())), 200


@bp.route(f"{API}/quality", methods=["GET"])
@require_auth
@require_super_admin
@rate_limit("120 per hour")
def quality():
    """The four rates each earlier phase promised would stay visible."""
    days = _days()
    return (
        jsonify(
            {
                "days": days,
                "generation": analytics.generation_quality(days),
                "solve": analytics.solve_quality(days),
                "marking": analytics.marking_quality(days),
                "provider": analytics.provider_reliability(days),
            }
        ),
        200,
    )
