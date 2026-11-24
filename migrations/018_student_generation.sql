-- ============================================================================
-- Migration 018 — generation bookkeeping on student jobs
--
-- Phase 3 reports to the student how many items a generation run produced and
-- how many the grounding validator threw out (spec §8.4, and Adam's call that
-- the student is told rather than the rejects being swallowed). That count is
-- also the measurement behind the spec §11 card-quality target, so it has to
-- survive the job rather than live only in a log line.
--
-- rejected_samples keeps a few of the discarded items — the quote the model
-- claimed and the reason — so a student can see what was dropped and we can
-- tell a prompt problem from a page problem. Capped by the writer, not here.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS.
-- ============================================================================

ALTER TABLE student_jobs ADD COLUMN IF NOT EXISTS items_generated INTEGER NOT NULL DEFAULT 0;
ALTER TABLE student_jobs ADD COLUMN IF NOT EXISTS items_rejected  INTEGER NOT NULL DEFAULT 0;
ALTER TABLE student_jobs ADD COLUMN IF NOT EXISTS rejected_samples JSONB;

-- Which pages a generation run covered. Regeneration after an edit only
-- revisits the chunks overlapping the pages that changed, so a job needs to
-- record what it actually looked at rather than being assumed to cover the
-- whole source.
ALTER TABLE student_jobs ADD COLUMN IF NOT EXISTS page_ids JSONB;
