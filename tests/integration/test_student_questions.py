"""
Integration — the "Ask about this card" counter (migration 025, D-058), on a
real database as student_api under RLS. A mocked cursor would accept a
column that does not exist; this one would not.
"""

import pytest

import config
from core.student_db import student_cursor
from services.student import usage
from tests.integration.test_student_isolation import (  # noqa: F401 - fixtures
    own_conn,
    pool,
)
from tests.integration.test_student_worker_jobs import student  # noqa: F401 - fixture


def test_questions_are_counted_per_day(student):  # noqa: F811
    with student_cursor(student) as cur:
        assert usage.questions_asked_today(cur, student) == 0
        usage.record_question(cur, student)
        usage.record_question(cur, student)
    with student_cursor(student, commit=False) as cur:
        assert usage.questions_asked_today(cur, student) == 2


def test_the_limit_is_enforced_from_the_real_counter(student, monkeypatch):  # noqa: F811
    monkeypatch.setattr(config, "STUDENT_DAILY_QUESTION_LIMIT", 2)
    with student_cursor(student) as cur:
        assert usage.check_question_allowance(cur, student) == 2
        usage.record_question(cur, student)
        usage.record_question(cur, student)
    with student_cursor(student, commit=False) as cur:
        with pytest.raises(usage.UsageLimitExceeded):
            usage.check_question_allowance(cur, student)
