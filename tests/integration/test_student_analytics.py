"""
Integration tests — the Phase 6 numbers, against seeded data.

A dashboard that runs without error and reports the wrong number is worse
than one that crashes, because nobody checks it. So these tests seed data
whose answers are known by hand and assert the exact figures, rather than
asserting that a query returned something.

The cost arithmetic matters most: D-007 deferred setting the daily page
limit until a measured cost per page existed, so `cost_per_page_usd` is a
number that will be used to make a decision.

Requires a disposable database (TEST_DATABASE_URL, or a local DATABASE_URL);
skipped otherwise, like the rest of the integration tier.
"""

import json

import pytest

import config
from tests.integration.conftest import make_user_id
from tests.integration.test_student_isolation import own_conn  # noqa: F401 - fixture


@pytest.fixture
def priced():
    """Known token prices, so the expected cost is arithmetic not a guess."""
    with patch_prices(0.10, 0.40):
        yield


def patch_prices(price_in, price_out):
    from unittest.mock import patch

    return patch.multiple(
        config,
        GEMINI_PRICE_PER_MTOK_IN=price_in,
        GEMINI_PRICE_PER_MTOK_OUT=price_out,
    )


@pytest.fixture
def seeded(own_conn, app):  # noqa: F811
    """One student with a known, hand-countable history.

      2 extract jobs      1,000,000 tokens in / 500,000 out  (round on purpose)
      10 pages extracted
      2 cards, 1 generate job that kept 8 and rejected 2
      2 solutions: one verified, one not; one of them a mismatch
      1 marked attempt: 3 points, 1 claimed without evidence
      4 reviews, 1 of them "Again"
      3 ai_log rows: 2 on the primary model, 1 on the fallback
    """
    uid = make_user_id()
    with own_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO users (user_id, name, email, role) VALUES (%s, %s, %s, 'student')",
            (uid, "Analytics Student", f"{uid}@example.edu"),
        )
        cur.execute(
            "INSERT INTO student_sources (id, user_id, title, status) "
            "VALUES (%s, %s, 'Lecture', 'ready')",
            (f"{uid}_src", uid),
        )

        # Two extract jobs, 1M in / 500k out in total.
        for n, (tin, tout) in enumerate([(600000, 300000), (400000, 200000)]):
            cur.execute(
                "INSERT INTO student_jobs (id, user_id, source_id, type, status, "
                " tokens_in, tokens_out) VALUES (%s, %s, %s, 'extract', 'done', %s, %s)",
                (f"{uid}_job{n}", uid, f"{uid}_src", tin, tout),
            )

        # One generate job: 8 kept, 2 rejected.
        cur.execute(
            "INSERT INTO student_jobs (id, user_id, source_id, type, status, "
            " items_generated, items_rejected, tokens_in, tokens_out) "
            "VALUES (%s, %s, %s, 'generate', 'done', 8, 2, 0, 0)",
            (f"{uid}_gen", uid, f"{uid}_src"),
        )

        cur.execute(
            "INSERT INTO student_usage_daily (user_id, date, pages_scanned) "
            "VALUES (%s, CURRENT_DATE, 10)",
            (uid,),
        )

        for n in range(2):
            cur.execute(
                "INSERT INTO student_cards (id, user_id, source_id, type, front, back, "
                " source_quote) VALUES (%s, %s, %s, 'basic', 'f', 'b', 'q')",
                (f"{uid}_card{n}", uid, f"{uid}_src"),
            )

        # Two solutions: one fully verified, one not; one mismatch.
        cur.execute(
            "INSERT INTO student_solutions (id, user_id, source_id, verified, "
            " mismatch_logged, steps_total, steps_verified) "
            "VALUES (%s, %s, %s, true, true, 3, 3)",
            (f"{uid}_sol0", uid, f"{uid}_src"),
        )
        cur.execute(
            "INSERT INTO student_solutions (id, user_id, source_id, verified, "
            " mismatch_logged, steps_total, steps_verified) "
            "VALUES (%s, %s, %s, false, false, 3, 1)",
            (f"{uid}_sol1", uid, f"{uid}_src"),
        )

        # One marked short answer: 3 points, 1 unevidenced.
        cur.execute(
            "INSERT INTO student_exercises (id, user_id, source_id, type, prompt, "
            " source_quote) VALUES (%s, %s, %s, 'short', 'p', 'q')",
            (f"{uid}_ex", uid, f"{uid}_src"),
        )
        cur.execute(
            "INSERT INTO student_attempts (id, user_id, exercise_id, answer, score, "
            " graded_by, criteria) VALUES (%s, %s, %s, 'a', 0.667, 'ai', %s)",
            (
                f"{uid}_att",
                uid,
                f"{uid}_ex",
                json.dumps(
                    [
                        {"point": "one", "met": True, "claimed_without_evidence": False},
                        {"point": "two", "met": True, "claimed_without_evidence": False},
                        {"point": "three", "met": False, "claimed_without_evidence": True},
                    ]
                ),
            ),
        )

        # Four reviews, one "Again".
        for n, rating in enumerate([1, 3, 3, 4]):
            cur.execute(
                "INSERT INTO student_card_reviews (id, user_id, card_id, rating) "
                "VALUES (%s, %s, %s, %s)",
                (f"{uid}_rev{n}", uid, f"{uid}_card0", rating),
            )

        # Three AI calls: two primary, one fallback.
        for n, model in enumerate(
            [config.GEMINI_STUDENT_MODEL, config.GEMINI_STUDENT_MODEL, "some-fallback-model"]
        ):
            cur.execute(
                "INSERT INTO student_ai_logs (id, user_id, job_id, provider, model, "
                " latency_ms) VALUES (%s, %s, %s, 'gemini', %s, 100)",
                (f"{uid}_log{n}", uid, f"{uid}_job0", model),
            )
    own_conn.commit()

    yield uid

    with own_conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE user_id = %s", (uid,))
    own_conn.commit()


@pytest.fixture
def analytics(app):
    """The module, inside an app context so the pool is available."""
    from services.student import analytics as module

    with app.app_context():
        yield module


class TestCost:
    def test_cost_per_page_is_the_number_d007_is_waiting_for(self, analytics, seeded):
        """1M in at $0.10/M + 500k out at $0.40/M = $0.10 + $0.20 = $0.30,
        over 10 pages = $0.03 a page. Worked by hand so the test is a
        check on the code rather than a copy of it."""
        with patch_prices(0.10, 0.40):
            summary = analytics.cost_summary(30)

        assert summary["tokens_in"] == 1_000_000
        assert summary["tokens_out"] == 500_000
        assert summary["pages_extracted"] == 10
        assert summary["estimated_cost_usd"] == pytest.approx(0.30)
        assert summary["cost_per_page_usd"] == pytest.approx(0.03)

    def test_cost_per_card_and_solution(self, analytics, seeded):
        with patch_prices(0.10, 0.40):
            summary = analytics.cost_summary(30)
        assert summary["cards_generated"] == 2
        assert summary["solutions"] == 2
        assert summary["cost_per_card_usd"] == pytest.approx(0.15)
        assert summary["cost_per_solution_usd"] == pytest.approx(0.15)

    def test_no_price_configured_reports_nothing_rather_than_guessing(
        self, analytics, seeded
    ):
        """A cost derived from a made-up price would be used to set the
        page limit. None is the honest answer."""
        with patch_prices(0, 0):
            summary = analytics.cost_summary(30)
        assert summary["estimated_cost_usd"] is None
        assert summary["cost_per_page_usd"] is None

    def test_the_monthly_run_rate_scales_the_window(self, analytics, seeded):
        with patch_prices(0.10, 0.40):
            fortnight = analytics.cost_summary(15)
        # The same $0.30 of spend, seen through a 15-day window, is $0.60/month.
        assert fortnight["monthly_run_rate_usd"] == pytest.approx(0.60)


class TestQuality:
    def test_the_reject_rate_is_what_phase_3_promised_to_make_visible(
        self, analytics, seeded
    ):
        q = analytics.generation_quality(30)
        assert (q["items_kept"], q["items_rejected"]) == (8, 2)
        assert q["reject_rate"] == pytest.approx(0.2)

    def test_solve_verification_and_mismatch_rates(self, analytics, seeded):
        q = analytics.solve_quality(30)
        assert q["solutions"] == 2
        assert q["verified_rate"] == pytest.approx(0.5)
        assert q["mismatch_rate"] == pytest.approx(0.5)
        # 4 of 6 steps across the two solutions.
        assert q["step_verification_rate"] == pytest.approx(4 / 6, abs=0.001)

    def test_the_ungrounded_rate_d033_promised_to_watch(self, analytics, seeded):
        q = analytics.marking_quality(30)
        assert q["attempts_marked"] == 1
        assert q["points_assessed"] == 3
        assert q["points_claimed_without_evidence"] == 1
        assert q["ungrounded_rate"] == pytest.approx(1 / 3, abs=0.001)

    def test_the_fallback_rate_that_job_columns_could_not_answer(
        self, analytics, seeded
    ):
        """student_jobs records only the model that finished, so a fallback
        left no trace until student_ai_logs existed."""
        q = analytics.provider_reliability(30)
        assert q["total_calls"] == 3
        assert q["fallback_rate"] == pytest.approx(1 / 3, abs=0.001)

    def test_the_again_rate(self, analytics, seeded):
        q = analytics.learning(30)
        assert q["reviews"] == 4
        assert q["again_rate"] == pytest.approx(0.25)


class TestHonestEmptyState:
    def test_ratios_are_none_not_zero_when_there_is_no_data(self, analytics):
        """"No data yet" and "zero per cent" are different facts, and a
        dashboard showing 0% for an empty pilot is lying in a way that
        looks like information."""
        assert analytics._ratio(0, 0) is None
        assert analytics._ratio(0, 5) == 0.0


class TestSmallNumbersAreSuppressed:
    def test_a_single_reviewer_is_not_reported_as_a_count(self, analytics, seeded):
        """With one student, "active reviewers: 1" is a roster, not a
        statistic."""
        q = analytics.learning(30)
        assert q["active_reviewers"] is None
        assert q["reviewers_suppressed"] is True

    def test_a_single_active_student_is_suppressed(self, analytics, seeded):
        q = analytics.adoption(30)
        assert q["active_students"] is None
        assert q["students_suppressed"] is True
        # The non-identifying total is still reported.
        assert q["sources_created"] >= 1
