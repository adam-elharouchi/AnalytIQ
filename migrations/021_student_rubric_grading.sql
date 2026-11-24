-- ============================================================================
-- Migration 021 — what a short answer was marked on, and what it earned
--
-- Phase 4 shipped MCQ and numeric grading in code and left short answers
-- recorded but unscored (D-011). This adds the three things the rubric grader
-- needs, and nothing else.
--
--   student_exercises.rubric_points
--       The criteria as a JSONB array of strings. `rubric` (TEXT) already
--       exists and holds the same thing as prose, because the Phase 3 prompt
--       asked for "a short list". That text is NOT migrated or dropped: it is
--       what every exercise generated before today has, and
--       services/student/rubric.py splits it into points as a fallback. New
--       exercises get the structured column from generate_items.v2.
--
--   student_attempts.criteria
--       Per-criterion outcome: [{point, met, evidence, grounded}, ...]. This
--       is the evidence behind the score rather than a restatement of it —
--       `evidence` is the span of the student's OWN answer that earned the
--       point, and `grounded` records whether that span was actually found
--       there. A criterion the model claimed without quotable evidence is
--       stored with grounded=false and does not count towards the score.
--
--   student_attempts.graded_at
--       Separate from created_at because they are no longer the same moment:
--       an attempt saved before this migration can be marked later, and a
--       backfill that silently rewrote created_at would destroy the record of
--       when the student actually answered.
--
-- `graded_by` already exists with CHECK (graded_by IN ('code', 'ai')) and
-- needs no change: the deterministic path (an empty answer) is 'code', the
-- rubric path is 'ai'.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS.
-- ============================================================================

ALTER TABLE student_exercises ADD COLUMN IF NOT EXISTS rubric_points JSONB;

ALTER TABLE student_attempts  ADD COLUMN IF NOT EXISTS criteria   JSONB;
ALTER TABLE student_attempts  ADD COLUMN IF NOT EXISTS graded_at  TIMESTAMP;

ALTER TABLE student_usage_daily ADD COLUMN IF NOT EXISTS answers_graded INTEGER NOT NULL DEFAULT 0;

--   student_usage_daily.answers_graded
--       Short-answer marking is the first student feature that costs an AI
--       call per *interaction* rather than per page, so it gets its own
--       counter and its own daily cap (D-034). Sharing the page allowance
--       would mean a student who marks ten answers cannot scan their lecture
--       — two unrelated activities competing for one budget.
--
-- The backfill asks one question: "which of my short answers are still
-- unmarked?" A partial index keeps that cheap and, more to the point, keeps
-- it cheap as the table grows, since the answer set shrinks towards zero
-- while the table does not.
CREATE INDEX IF NOT EXISTS idx_student_attempts_ungraded
    ON student_attempts (user_id, created_at)
    WHERE score IS NULL;
