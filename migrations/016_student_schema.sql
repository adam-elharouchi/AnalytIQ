-- ============================================================================
-- Migration 016 — AnalytIQ Mobile student schema
--
-- The student side of the pivot described in AnalytIQ_Mobile_Spec.pdf §7:
-- students scan their own material and get flashcards, exercises and verified
-- solutions. No professor and no class is involved, so none of these tables
-- reference classes, chapters or tenants.
--
-- Conventions, chosen to match the existing schema rather than the spec's
-- pseudo-DDL (see docs/DECISIONS.md D-012):
--
--   * Every table is prefixed `student_` so ownership is unmistakable, and
--     lives in `public` alongside the professor tables.
--   * Ids are VARCHAR(255) holding gen_random_uuid()::text, not uuid — the
--     whole codebase keys this way and users is keyed by the user_id string,
--     not its SERIAL id.
--   * Every table carries user_id REFERENCES users(user_id) ON DELETE CASCADE.
--     The cascade is what makes "delete account removes every row" (spec §12)
--     true at the database level rather than in application code. It is also
--     what the Row Level Security policies in 017 key on — every table has the
--     column, including the ones the spec scopes only by parent id, so a policy
--     never has to join to find an owner.
--   * Timestamps are TIMESTAMP DEFAULT CURRENT_TIMESTAMP, as elsewhere.
--
-- All of spec §7 is created here, including tables that stay empty until later
-- phases (cards in Phase 3, solutions in Phase 4b). One coherent schema beats
-- five migrations, and an empty table costs nothing. Corrections the build
-- turns up arrive as 018+, not as edits to this file.
--
-- Idempotent: every statement is IF NOT EXISTS.
-- ============================================================================

-- ---------------------------------------------------------------------------
-- 1. Profile, courses
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student_profiles (
    id           VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id      VARCHAR(255) NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE CASCADE,
    display_name VARCHAR(255),
    school       VARCHAR(255),                 -- optional; no tenant link
    daily_goal   INTEGER      NOT NULL DEFAULT 20,
    created_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at   TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_profiles_user ON student_profiles (user_id);

CREATE TABLE IF NOT EXISTS student_courses (
    id         VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id    VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    name       VARCHAR(255) NOT NULL,
    color      VARCHAR(32),
    created_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_courses_user ON student_courses (user_id);

-- ---------------------------------------------------------------------------
-- 2. Sources and pages
--
-- mode  : page    — slides/notes/textbook pages, becomes a deck
--         problem — one question in a frame, becomes a worked solution
-- kind  : photos | pdf | text
-- status: uploaded → extracting → generating → ready, or failed
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student_sources (
    id         VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id    VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    course_id  VARCHAR(255) REFERENCES student_courses(id) ON DELETE SET NULL,
    title      VARCHAR(500),
    mode       VARCHAR(20)  NOT NULL DEFAULT 'page'
                   CHECK (mode IN ('page', 'problem')),
    kind       VARCHAR(20)  NOT NULL DEFAULT 'photos'
                   CHECK (kind IN ('photos', 'pdf', 'text')),
    status     VARCHAR(20)  NOT NULL DEFAULT 'uploaded'
                   CHECK (status IN ('uploaded', 'extracting', 'generating', 'ready', 'failed')),
    page_count INTEGER      NOT NULL DEFAULT 0,
    created_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_sources_user   ON student_sources (user_id);
CREATE INDEX IF NOT EXISTS idx_student_sources_course ON student_sources (course_id);
CREATE INDEX IF NOT EXISTS idx_student_sources_status ON student_sources (status);

-- image_hash is the fingerprint behind spec §5.6's "the same page is never
-- processed twice". Unique per user, not globally: two students may legitimately
-- scan the same textbook page, and sharing an extraction across accounts would
-- leak one student's corrections into another's deck.
CREATE TABLE IF NOT EXISTS student_source_pages (
    id             VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id        VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    source_id      VARCHAR(255) NOT NULL REFERENCES student_sources(id) ON DELETE CASCADE,
    page_no        INTEGER      NOT NULL,
    storage_path   TEXT,
    image_hash     VARCHAR(64),
    extracted_text TEXT,
    headings       JSONB,
    formulas       JSONB,
    tables         JSONB,
    diagram_notes  TEXT,
    confidence     NUMERIC(4,3),
    user_edited    BOOLEAN      NOT NULL DEFAULT false,
    created_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (source_id, page_no)
);
CREATE INDEX IF NOT EXISTS idx_student_pages_user   ON student_source_pages (user_id);
CREATE INDEX IF NOT EXISTS idx_student_pages_source ON student_source_pages (source_id, page_no);
CREATE INDEX IF NOT EXISTS idx_student_pages_hash   ON student_source_pages (user_id, image_hash);

-- ---------------------------------------------------------------------------
-- 3. Jobs and AI logging
--
-- tokens_in/tokens_out are what D-007 measures to set the daily page limit from
-- real cost rather than a guess.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student_jobs (
    id          VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id     VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    source_id   VARCHAR(255) REFERENCES student_sources(id) ON DELETE CASCADE,
    type        VARCHAR(20)  NOT NULL CHECK (type IN ('extract', 'generate', 'solve')),
    status      VARCHAR(20)  NOT NULL DEFAULT 'queued'
                    CHECK (status IN ('queued', 'running', 'done', 'failed')),
    provider    VARCHAR(50),
    model       VARCHAR(100),
    tokens_in   INTEGER,
    tokens_out  INTEGER,
    error       TEXT,
    celery_task_id VARCHAR(255),
    started_at  TIMESTAMP,
    finished_at TIMESTAMP,
    created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_jobs_user   ON student_jobs (user_id);
CREATE INDEX IF NOT EXISTS idx_student_jobs_source ON student_jobs (source_id);
CREATE INDEX IF NOT EXISTS idx_student_jobs_status ON student_jobs (status);

CREATE TABLE IF NOT EXISTS student_ai_logs (
    id             VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id        VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    job_id         VARCHAR(255) REFERENCES student_jobs(id) ON DELETE CASCADE,
    prompt_version VARCHAR(20),
    provider       VARCHAR(50),
    model          VARCHAR(100),
    latency_ms     INTEGER,
    response       TEXT,                        -- truncated by the caller
    error          TEXT,
    created_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_ai_logs_user ON student_ai_logs (user_id);
CREATE INDEX IF NOT EXISTS idx_student_ai_logs_job  ON student_ai_logs (job_id);

-- ---------------------------------------------------------------------------
-- 4. Cards and the review schedule (filled from Phase 3 / Phase 4)
--
-- source_quote is the grounding contract from spec §5.2: every card keeps the
-- sentence it came from, and the Phase 3 validator rejects any card whose quote
-- is not in the chunk. NOT NULL on purpose — a card with no provenance should
-- be impossible to store, not merely discouraged.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student_cards (
    id             VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id        VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    course_id      VARCHAR(255) REFERENCES student_courses(id) ON DELETE SET NULL,
    source_id      VARCHAR(255) REFERENCES student_sources(id) ON DELETE CASCADE,
    source_page_id VARCHAR(255) REFERENCES student_source_pages(id) ON DELETE SET NULL,
    type           VARCHAR(20)  NOT NULL DEFAULT 'basic'
                       CHECK (type IN ('basic', 'cloze')),
    front          TEXT         NOT NULL,
    back           TEXT         NOT NULL,
    source_quote   TEXT         NOT NULL,
    status         VARCHAR(20)  NOT NULL DEFAULT 'active'
                       CHECK (status IN ('active', 'suspended', 'deleted')),
    user_edited    BOOLEAN      NOT NULL DEFAULT false,
    created_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_cards_user   ON student_cards (user_id);
CREATE INDEX IF NOT EXISTS idx_student_cards_source ON student_cards (source_id);
CREATE INDEX IF NOT EXISTS idx_student_cards_course ON student_cards (course_id, status);

-- FSRS state, one row per card. due_at drives the daily queue.
CREATE TABLE IF NOT EXISTS student_card_state (
    id             VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id        VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    card_id        VARCHAR(255) NOT NULL UNIQUE REFERENCES student_cards(id) ON DELETE CASCADE,
    due_at         TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP,
    stability      DOUBLE PRECISION,
    difficulty     DOUBLE PRECISION,
    reps           INTEGER      NOT NULL DEFAULT 0,
    lapses         INTEGER      NOT NULL DEFAULT 0,
    state          VARCHAR(20)  NOT NULL DEFAULT 'new'
                       CHECK (state IN ('new', 'learning', 'review', 'relearning')),
    created_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_card_state_due ON student_card_state (user_id, due_at);

CREATE TABLE IF NOT EXISTS student_card_reviews (
    id              VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id         VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    card_id         VARCHAR(255) NOT NULL REFERENCES student_cards(id) ON DELETE CASCADE,
    rating          SMALLINT     NOT NULL CHECK (rating BETWEEN 1 AND 4),  -- Again/Hard/Good/Easy
    reviewed_at     TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    elapsed_days    DOUBLE PRECISION,
    scheduled_days  DOUBLE PRECISION,
    created_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_card_reviews_card ON student_card_reviews (card_id, reviewed_at);
CREATE INDEX IF NOT EXISTS idx_student_card_reviews_user ON student_card_reviews (user_id, reviewed_at);

-- ---------------------------------------------------------------------------
-- 5. Exercises, solutions, attempts (filled from Phase 3 / 4 / 4b)
--
-- tolerance is for numeric answers, graded in code (spec §8.6). rubric is for
-- short answers, graded by the AI grader that D-011 schedules as Phase 4c.
-- parent_exercise_id links a "similar problem" back to the one it varies.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student_exercises (
    id                 VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id            VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    course_id          VARCHAR(255) REFERENCES student_courses(id) ON DELETE SET NULL,
    source_id          VARCHAR(255) REFERENCES student_sources(id) ON DELETE CASCADE,
    source_page_id     VARCHAR(255) REFERENCES student_source_pages(id) ON DELETE SET NULL,
    parent_exercise_id VARCHAR(255) REFERENCES student_exercises(id) ON DELETE CASCADE,
    type               VARCHAR(20)  NOT NULL
                           CHECK (type IN ('mcq', 'short', 'numeric')),
    prompt             TEXT         NOT NULL,
    options            JSONB,
    correct_answer     TEXT,
    tolerance          DOUBLE PRECISION,
    rubric             TEXT,
    explanation        TEXT,
    source_quote       TEXT         NOT NULL,
    status             VARCHAR(20)  NOT NULL DEFAULT 'active'
                           CHECK (status IN ('active', 'suspended', 'deleted')),
    user_edited        BOOLEAN      NOT NULL DEFAULT false,
    created_at         TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at         TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_exercises_user   ON student_exercises (user_id);
CREATE INDEX IF NOT EXISTS idx_student_exercises_source ON student_exercises (source_id);
CREATE INDEX IF NOT EXISTS idx_student_exercises_parent ON student_exercises (parent_exercise_id);

-- verified is true only when every step computed in code (spec §8.5). An
-- unverifiable problem is stored with verified = false and labelled in the UI,
-- never silently trusted — see docs/DECISIONS.md D-008.
CREATE TABLE IF NOT EXISTS student_solutions (
    id              VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id         VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    source_id       VARCHAR(255) NOT NULL REFERENCES student_sources(id) ON DELETE CASCADE,
    problem_latex   TEXT,
    steps           JSONB,            -- [{step, expression, result}, ...]
    computed_answer TEXT,
    ai_answer       TEXT,
    verified        BOOLEAN      NOT NULL DEFAULT false,
    method          VARCHAR(100),
    mismatch_logged BOOLEAN      NOT NULL DEFAULT false,
    created_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_solutions_source ON student_solutions (source_id);
CREATE INDEX IF NOT EXISTS idx_student_solutions_user   ON student_solutions (user_id);

CREATE TABLE IF NOT EXISTS student_attempts (
    id          VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id     VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    exercise_id VARCHAR(255) NOT NULL REFERENCES student_exercises(id) ON DELETE CASCADE,
    answer      TEXT,
    score       NUMERIC(4,3) CHECK (score IS NULL OR (score >= 0 AND score <= 1)),
    feedback    TEXT,
    graded_by   VARCHAR(10)  CHECK (graded_by IS NULL OR graded_by IN ('code', 'ai')),
    created_at  TIMESTAMP    DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_student_attempts_user     ON student_attempts (user_id, created_at);
CREATE INDEX IF NOT EXISTS idx_student_attempts_exercise ON student_attempts (exercise_id);

-- ---------------------------------------------------------------------------
-- 6. Usage, for the daily page limit and the spend cap (spec §5.6, D-007)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS student_usage_daily (
    id              VARCHAR(255) PRIMARY KEY DEFAULT gen_random_uuid()::text,
    user_id         VARCHAR(255) NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    date            DATE         NOT NULL DEFAULT CURRENT_DATE,
    pages_scanned   INTEGER      NOT NULL DEFAULT 0,
    items_generated INTEGER      NOT NULL DEFAULT 0,
    created_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP    DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, date)
);
CREATE INDEX IF NOT EXISTS idx_student_usage_user_date ON student_usage_daily (user_id, date);
