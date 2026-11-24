-- ============================================================================
-- Migration 020 — say *which* step could not be checked, and why
--
-- student_solutions (migration 016) has a single `verified` boolean. That is
-- enough to decide which badge to show, and not enough to be honest with the
-- student: a solution where step 4 of 6 defeated the engine looks exactly like
-- one where nothing could be checked at all.
--
-- Phase 4b therefore records the reason per step inside `steps` JSONB
-- (each entry gains `verified` and, when false, `reason`), and summarises it
-- here:
--
--   * steps_total / steps_verified — the counts the UI puts on the badge
--                     ("4 of 6 steps checked") without re-walking the JSONB.
--   * unverified_reason — one short phrase for the whole solution, e.g.
--                     "step 4: SymPy could not evaluate this expression" or
--                     "timed out after 5s". Shown to the student verbatim, so
--                     it is written for a human, not for a log.
--
-- Why this is not left in the JSONB alone: the home screen and any future
-- "unverified solutions" list need to filter and count without parsing every
-- row, and a JSONB predicate for that is both slower and easier to get wrong.
--
-- `method` already exists and keeps its meaning (which engine answered:
-- 'sympy', 'finance:npv', ...). This migration does not change it.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS.
-- ============================================================================

ALTER TABLE student_solutions ADD COLUMN IF NOT EXISTS steps_total        INTEGER NOT NULL DEFAULT 0;
ALTER TABLE student_solutions ADD COLUMN IF NOT EXISTS steps_verified     INTEGER NOT NULL DEFAULT 0;
ALTER TABLE student_solutions ADD COLUMN IF NOT EXISTS unverified_reason  TEXT;

-- A solve is a job like any other, so it reports through student_jobs. That
-- table's `type` is a free VARCHAR (migration 016) and already carries
-- 'extract' and 'generate'; 'solve' needs no DDL. This index serves the
-- "is my solve done yet" poll, which filters on source and type.
CREATE INDEX IF NOT EXISTS idx_student_jobs_source_type
    ON student_jobs (source_id, type, created_at DESC);

-- The solve screen opens on "my most recent solutions", newest first.
CREATE INDEX IF NOT EXISTS idx_student_solutions_user_created
    ON student_solutions (user_id, created_at DESC);
