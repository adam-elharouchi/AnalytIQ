-- ============================================================================
-- Migration 022 — 'solving' is a real source status
--
-- Phase 4b added solve mode, and blueprints/student.py::start_solve sets
--
--     UPDATE student_sources SET status = 'solving' ...
--
-- but migration 016's CHECK constraint only allows uploaded / extracting /
-- generating / ready / failed. Against a real database that UPDATE raises
-- check_violation, the transaction aborts, and POST /sources/<id>/solve
-- returns a 500. Solve mode could not work in production.
--
-- It was not caught because every route test mocks the cursor — a MagicMock
-- accepts any SQL at all — and the Phase 4b integration tests inserted rows
-- directly rather than going through the route. tests/integration/
-- test_student_source_status.py now checks every status the application
-- writes against the live constraint, so the next one fails in CI instead of
-- in front of a student.
--
-- Rewritten rather than extended because Postgres has no "ALTER CONSTRAINT"
-- for a CHECK: drop and recreate is the supported path. Named explicitly so
-- this is repeatable; migration 016 let Postgres generate
-- `student_sources_status_check`, which is the name used here.
--
-- Idempotent: DROP ... IF EXISTS, then add.
-- ============================================================================

ALTER TABLE student_sources DROP CONSTRAINT IF EXISTS student_sources_status_check;

ALTER TABLE student_sources ADD CONSTRAINT student_sources_status_check
    CHECK (status IN ('uploaded', 'extracting', 'generating', 'solving', 'ready', 'failed'));
