-- ============================================================================
-- Migration 019 — the two pieces of FSRS state the schema was missing
--
-- student_card_state (migration 016) was written from the spec's §7 table,
-- which lists stability, difficulty, reps, lapses and state. The FSRS
-- implementation also carries:
--
--   * step          — which learning step a card is on. Without it a card in
--                     learning restarts its steps on every review, so the
--                     1min/10min ladder never progresses to the first real
--                     interval.
--   * last_reviewed_at — when it was last seen. FSRS computes the next
--                     interval from the elapsed time since that moment, not
--                     from now, so losing it makes every interval wrong after
--                     a gap.
--
-- Both are nullable: a card that has never been reviewed has neither, which is
-- also what FSRS expects for a new card.
--
-- Timestamps stay TIMESTAMP (naive UTC) to match every other table in this
-- schema; the application converts at the boundary, and Celery is already
-- configured UTC-only.
--
-- Idempotent: ADD COLUMN IF NOT EXISTS.
-- ============================================================================

ALTER TABLE student_card_state ADD COLUMN IF NOT EXISTS step INTEGER;
ALTER TABLE student_card_state ADD COLUMN IF NOT EXISTS last_reviewed_at TIMESTAMP;

-- The daily queue is "my cards, due now, not suspended", ordered by due_at.
-- The existing index is (user_id, due_at); this one lets the queue skip
-- suspended and deleted cards without a second pass.
CREATE INDEX IF NOT EXISTS idx_student_cards_user_status
    ON student_cards (user_id, status);
