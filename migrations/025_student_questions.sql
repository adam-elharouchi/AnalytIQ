-- ============================================================================
-- Migration 025 — a daily counter for "Ask about this card" (D-058)
--
--   student_usage_daily.questions_asked
--       Each question is one AI call, made while the student waits. It gets
--       its own counter and cap, like answers_graded (migration 021, D-034):
--       sharing the page allowance would let a curious evening of questions
--       stop a student scanning tomorrow's lecture, for no reason they could
--       work out.
--
-- The table already has RLS (migration 017) and student_api's grants cover
-- every column, so a new column needs nothing else.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS.
-- ============================================================================

ALTER TABLE student_usage_daily ADD COLUMN IF NOT EXISTS questions_asked INTEGER NOT NULL DEFAULT 0;
