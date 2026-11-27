"""
Cost control for AnalytIQ Mobile (spec §5.6, docs/DECISIONS.md D-007).

Extraction is the dominant cost of the product — one vision call per page, so
a 20-page scan is 20 calls before a single card exists. At the pilot's ~$50/month
budget the daily page limit is not a nicety; it is the mechanism that keeps the
bill at $50.

Two limits, deliberately different in kind:

  * a per-student daily page limit, which is a fairness and runaway guard, and
  * a global monthly page cap, which is the backstop on the bill itself.

Both fail closed: when the limit cannot be read, the scan is refused rather
than waved through, because an unreadable counter is exactly the situation in
which a runaway would otherwise go unnoticed.

The daily default is a placeholder. Phase 2 records real token counts per job
(student_jobs.tokens_in / tokens_out), so the number can be set from a measured
cost per page rather than a guess — that is the whole point of logging them
before the limit matters.
"""

import logging

import config

logger = logging.getLogger(__name__)


class UsageLimitExceeded(RuntimeError):
    """A scan would exceed the daily page limit or the monthly cap."""

    def __init__(self, message, scope, limit, used):
        super().__init__(message)
        self.scope = scope  # "daily" | "monthly"
        self.limit = limit
        self.used = used


def pages_used_today(cur, user_id):
    """Pages this student has already had extracted today."""
    cur.execute(
        "SELECT COALESCE(pages_scanned, 0) FROM student_usage_daily "
        "WHERE user_id = %s AND date = CURRENT_DATE",
        (user_id,),
    )
    row = cur.fetchone()
    return int(row[0]) if row else 0


def pages_used_this_month(cur):
    """Pages extracted across all students this calendar month.

    Runs inside a student session, so RLS scopes it to the caller — which
    makes it a per-student monthly figure, not a platform-wide one. That is
    the conservative reading: a single runaway account is the realistic
    failure mode, and a true platform total needs a privileged query that
    Phase 6's admin view will add.
    """
    cur.execute(
        "SELECT COALESCE(SUM(pages_scanned), 0) FROM student_usage_daily "
        "WHERE date >= date_trunc('month', CURRENT_DATE)"
    )
    row = cur.fetchone()
    return int(row[0]) if row else 0


def check_allowance(cur, user_id, pages_requested):
    """Raise UsageLimitExceeded unless this scan fits inside both limits.

    Called before a job is enqueued, so a student is told immediately rather
    than watching a scan start and die.
    """
    if pages_requested <= 0:
        return

    daily_limit = config.STUDENT_DAILY_PAGE_LIMIT
    monthly_cap = config.STUDENT_MONTHLY_PAGE_CAP

    try:
        used_today = pages_used_today(cur, user_id)
        used_month = pages_used_this_month(cur)
    except Exception as exc:
        # Fail closed. An unreadable counter is precisely when a runaway would
        # otherwise go unnoticed.
        logger.error("Could not read usage counters; refusing the scan", exc_info=True)
        raise UsageLimitExceeded(
            "Could not check your daily limit. Please try again shortly.",
            scope="daily",
            limit=daily_limit,
            used=-1,
        ) from exc

    if used_today + pages_requested > daily_limit:
        raise UsageLimitExceeded(
            f"That would be {used_today + pages_requested} pages today, over your "
            f"daily limit of {daily_limit}. Your limit resets at midnight UTC.",
            scope="daily",
            limit=daily_limit,
            used=used_today,
        )

    if used_month + pages_requested > monthly_cap:
        raise UsageLimitExceeded(
            f"That would pass this month's cap of {monthly_cap} pages.",
            scope="monthly",
            limit=monthly_cap,
            used=used_month,
        )


def record_pages(cur, user_id, pages):
    """Add to today's counter. Called once a job has actually done the work."""
    if pages <= 0:
        return
    cur.execute(
        """INSERT INTO student_usage_daily (user_id, date, pages_scanned)
           VALUES (%s, CURRENT_DATE, %s)
           ON CONFLICT (user_id, date) DO UPDATE
               SET pages_scanned = student_usage_daily.pages_scanned + EXCLUDED.pages_scanned,
                   updated_at    = CURRENT_TIMESTAMP""",
        (user_id, pages),
    )


# ---------------------------------------------------------------------------
# Short-answer marking (Phase 4c, D-034)
# ---------------------------------------------------------------------------
#
# This is the first student feature whose cost is per *interaction* rather
# than per page, so it gets its own counter and its own cap. Sharing the page
# allowance would make two unrelated activities compete: a student who marks
# ten answers could then not scan their lecture, for no reason they could
# work out.


def answers_graded_today(cur, user_id):
    """Short answers this student has already had marked today."""
    cur.execute(
        "SELECT COALESCE(answers_graded, 0) FROM student_usage_daily "
        "WHERE user_id = %s AND date = CURRENT_DATE",
        (user_id,),
    )
    row = cur.fetchone()
    return int(row[0]) if row else 0


def check_grading_allowance(cur, user_id, answers_requested=1):
    """Raise UsageLimitExceeded unless this marking fits inside the daily cap.

    Fails closed for the same reason check_allowance does: an unreadable
    counter is exactly when a runaway would go unnoticed. The difference is
    what happens next — a refused marking leaves the attempt *saved and
    unmarked*, which is a state the product already supports, so nothing the
    student wrote is lost.
    """
    if answers_requested <= 0:
        return

    limit = config.STUDENT_DAILY_GRADING_LIMIT

    try:
        used = answers_graded_today(cur, user_id)
    except Exception as exc:
        logger.error("Could not read the grading counter; refusing to mark", exc_info=True)
        raise UsageLimitExceeded(
            "Could not check your daily marking limit. Your answer is saved; "
            "try marking it again shortly.",
            scope="grading",
            limit=limit,
            used=-1,
        ) from exc

    if used + answers_requested > limit:
        raise UsageLimitExceeded(
            f"That would be {used + answers_requested} answers marked today, over your "
            f"daily limit of {limit}. Your answer is saved and can be marked after "
            f"midnight UTC.",
            scope="grading",
            limit=limit,
            used=used,
        )


def record_grading(cur, user_id, answers=1):
    """Add to today's marking counter, once the work has actually happened."""
    if answers <= 0:
        return
    cur.execute(
        """INSERT INTO student_usage_daily (user_id, date, answers_graded)
           VALUES (%s, CURRENT_DATE, %s)
           ON CONFLICT (user_id, date) DO UPDATE
               SET answers_graded = student_usage_daily.answers_graded + EXCLUDED.answers_graded,
                   updated_at     = CURRENT_TIMESTAMP""",
        (user_id, answers),
    )


# ---------------------------------------------------------------------------
# Ask about this card (N3, D-058)
# ---------------------------------------------------------------------------
#
# Per interaction, like marking, so it gets its own counter and cap for the
# same reason (D-034): one activity must not use up another's allowance.


def questions_asked_today(cur, user_id):
    """Questions this student has already asked today."""
    cur.execute(
        "SELECT COALESCE(questions_asked, 0) FROM student_usage_daily "
        "WHERE user_id = %s AND date = CURRENT_DATE",
        (user_id,),
    )
    row = cur.fetchone()
    return int(row[0]) if row else 0


def check_question_allowance(cur, user_id):
    """Raise UsageLimitExceeded unless one more question fits today.

    Fails closed, like the others: an unreadable counter is when a runaway
    would go unnoticed.
    """
    limit = config.STUDENT_DAILY_QUESTION_LIMIT
    try:
        used = questions_asked_today(cur, user_id)
    except Exception as exc:
        logger.error("Could not read the question counter; refusing", exc_info=True)
        raise UsageLimitExceeded(
            "Could not check your daily question limit. Try again shortly.",
            scope="questions",
            limit=limit,
            used=-1,
        ) from exc
    if used + 1 > limit:
        raise UsageLimitExceeded(
            f"That's your {limit} questions for today. Ask again after midnight UTC.",
            scope="questions",
            limit=limit,
            used=used,
        )
    return limit - used


def record_question(cur, user_id):
    """Add one to today's question counter, once the answer exists."""
    cur.execute(
        """INSERT INTO student_usage_daily (user_id, date, questions_asked)
           VALUES (%s, CURRENT_DATE, 1)
           ON CONFLICT (user_id, date) DO UPDATE
               SET questions_asked = student_usage_daily.questions_asked + 1,
                   updated_at      = CURRENT_TIMESTAMP""",
        (user_id,),
    )
