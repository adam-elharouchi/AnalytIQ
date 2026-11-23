-- ============================================================================
-- Migration 017 — Row Level Security for the student tables
--
-- Why this migration is not just "ALTER TABLE ... ENABLE ROW LEVEL SECURITY":
--
-- AnalytIQ does not reach Postgres through Supabase's Data API. It connects
-- with psycopg2 over DATABASE_URL as the role that owns these tables, and a
-- table owner is not subject to its own policies. Enabling RLS and stopping
-- there would produce a schema that *looks* protected — the Supabase dashboard
-- would stop warning about it — while every application query still read every
-- row. Policies keyed on auth.uid() would be worse than useless here, because
-- auth.uid() is NULL on a direct connection.
--
-- So isolation needs a role the policies actually apply to:
--
--   1. `student_api` — NOLOGIN, NOBYPASSRLS. Nothing connects as it; student
--      requests SET LOCAL ROLE into it for the life of one transaction.
--   2. The current user is granted membership so SET ROLE is permitted.
--   3. Policies compare user_id against current_setting('app.user_id', true),
--      which core/student_db.py sets per transaction with set_config().
--
-- Fail-closed by construction: with app.user_id unset, current_setting(...,
-- true) returns NULL, `user_id = NULL` is NULL rather than true, and every
-- policy denies. A query that forgets its WHERE clause returns nothing instead
-- of everything.
--
-- RLS is deliberately NOT forced on the owner. Migrations, maintenance scripts
-- and account deletion run as the owner and must keep working; the owner path
-- is trusted, the student path is not. See docs/DECISIONS.md D-002.
--
-- Idempotent: the role is created only if absent, and every policy is dropped
-- before it is created.
-- ============================================================================

-- ---------------------------------------------------------------------------
-- 1. The role
--
-- NOBYPASSRLS is the whole point and is stated explicitly rather than relied on
-- as the default. Membership is granted to current_user — not a hardcoded
-- 'postgres' — so this works whatever role DATABASE_URL connects as, locally,
-- in CI and on Supabase.
-- ---------------------------------------------------------------------------
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'student_api') THEN
        CREATE ROLE student_api NOLOGIN NOBYPASSRLS;
    END IF;
END
$$;

-- Membership. SET ROLE is only permitted for a role that is a member of the
-- target, so every role the application might connect as needs it, not just
-- whoever happens to run this migration.
--
-- This matters on Supabase specifically. Migrations may be applied from the SQL
-- editor (as `postgres`) while the application connects through the Supavisor
-- pooler, and the deploy-time role and the runtime role are not guaranteed to
-- be the same. If the runtime role is not a member, every student query fails
-- at request time with "permission denied to set role" — an outage confined to
-- the student routes, with an error that does not say what is wrong.
--
-- So membership is granted to each of: whoever is running this migration, the
-- role that owns the student tables, and `postgres` when it exists. Those are
-- all already more privileged than student_api, which holds nothing but DML on
-- thirteen tables, so this grants no one any new capability.
--
-- If the runtime role is none of the three, core/student_db.py raises an error
-- naming the exact GRANT to run.
DO $$
DECLARE
    r text;
    table_owner text;
    candidates text[];
BEGIN
    SELECT tableowner INTO table_owner
      FROM pg_tables
     WHERE schemaname = 'public' AND tablename = 'student_sources';

    candidates := ARRAY[current_user];
    IF table_owner IS NOT NULL AND NOT (table_owner = ANY(candidates)) THEN
        candidates := candidates || table_owner;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres')
       AND NOT ('postgres' = ANY(candidates)) THEN
        candidates := candidates || 'postgres';
    END IF;

    FOREACH r IN ARRAY candidates LOOP
        BEGIN
            EXECUTE format('GRANT student_api TO %I', r);
        EXCEPTION
            WHEN duplicate_object THEN NULL;         -- already a member
            WHEN insufficient_privilege THEN
                RAISE NOTICE 'Could not grant student_api to %; SET ROLE will fail for it', r;
        END;
    END LOOP;
END
$$;

GRANT USAGE ON SCHEMA public TO student_api;

-- ---------------------------------------------------------------------------
-- 2. Privileges, RLS and one owner-scoped policy per student table
--
-- Done in a loop so a table added later cannot be forgotten: add it to the
-- list and it gets identical treatment. Every student table carries user_id
-- (see 016), so no policy needs a join to find the owner.
-- ---------------------------------------------------------------------------
DO $$
DECLARE
    t text;
    student_tables text[] := ARRAY[
        'student_profiles',
        'student_courses',
        'student_sources',
        'student_source_pages',
        'student_jobs',
        'student_ai_logs',
        'student_cards',
        'student_card_state',
        'student_card_reviews',
        'student_exercises',
        'student_solutions',
        'student_attempts',
        'student_usage_daily'
    ];
BEGIN
    FOREACH t IN ARRAY student_tables LOOP
        EXECUTE format(
            'GRANT SELECT, INSERT, UPDATE, DELETE ON %I TO student_api', t);
        EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', t);
        EXECUTE format('DROP POLICY IF EXISTS %I ON %I', t || '_owner', t);
        EXECUTE format($f$
            CREATE POLICY %I ON %I
                FOR ALL
                TO student_api
                USING      (user_id = current_setting('app.user_id', true))
                WITH CHECK (user_id = current_setting('app.user_id', true))
        $f$, t || '_owner', t);
    END LOOP;
END
$$;
