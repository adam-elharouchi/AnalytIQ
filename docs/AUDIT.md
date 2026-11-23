# Phase 0 Audit — AnalytIQ as it exists today

**Prepared:** 2026-11-23
**Against:** `AnalytIQ_Mobile_Spec.pdf` (Adam El Harouchi, 2026-11-23)
**Branch:** `claude/tender-brahmagupta-k19rxp` (HEAD `8dafec6`)
**Method:** read of every module in `app.py`, `core/`, `blueprints/`, `services/`,
`repositories/`, `workers/`, `migrations/`, `templates/`, `static/`,
`.github/workflows/`, plus a full run of the test suite on this machine.

> **Phase 0 rule observed: no existing code was changed.** The only new file in
> this phase is this document. The test run produced coverage artifacts, which
> were deleted; `git status` is clean apart from `docs/AUDIT.md`.

---

## 0. Decisions taken (Adam, 2026-11-23)

Answers to all six of spec §15's questions, plus two product directives given
with them. These are decisions, not proposals. They also close two of the seven
questions this audit raised in §7 (the frontend stack and the feature flags),
leaving the four in the revised §7.

| # | Question | Answer | What it changes here |
|---|---|---|---|
| — | Chat bot | **Keep it** | `blueprints/ai.py` + the conversation API move from untouched to **reuse**. See §3.11 |
| — | UI and style | **Keep the current look, adapt it to the phone** | Settles §7 Q3: **no HTMX, Alpine or Tailwind.** Reuse the existing token layer and vanilla-JS house style. See §3.12 |
| 1 | Professor version live or frozen? | **Already frozen, not in use** | Materially relaxes the containment rules. See §6 |
| 2 | Keep the AnalytIQ name? | **Yes** | No rename work; one brand, one `styles.css` |
| 3 | Subjects at first? | **Business, finance, analytics only** | Generation prompts tuned to those; not a hard filter on input |
| 4 | Primary AI provider and budget? | **Gemini, same API key. ~$50/month** | Gemini stays primary. The budget becomes a hard design constraint — see below |
| 5 | Pilot cohort? | **None yet; Adam recruits when ready** | Phase 7 has no date. Phase 6 instrumentation still gets built, so the numbers exist when the cohort does |
| 6 | Problem mode scope? | **General math too**, not just finance/stats | Widens the §3.13 solve engine: SymPy carries general math, with finance formulas (NPV/IRR/regression) as named special cases |

### What the frozen professor product changes

The audit was written assuming live professor users, which drove most of its
"copy, don't share" and "don't touch" advice. With the product frozen and unused:

- Shared code **can** be refactored in place where that is genuinely cleaner —
  including `services/exercise_generator.py`, which §3.5 previously said to leave
  alone only because a live path depended on its current behaviour.
- Global feature flags (`FEATURE_PDF_CHUNKING`, `FEATURE_ASYNC_TASKS`,
  `FEATURE_EMAIL`) **can** be flipped globally instead of forced per-task. That
  removes §7 Q6 as a question and simplifies Phases 2 and 3.
- `core/database.py` connection handling is no longer high-risk to change, which
  makes real RLS (§3.2 option B) considerably cheaper than when this audit was
  written. See the revised recommendation in §7 Q1.

Two things do **not** change. The 890-test suite still gets kept green — it is
17 seconds of insurance and the fastest way to know a refactor went wrong, not a
courtesy to absent users. And student tables still go in their own migration with
their own names, because mixing them into the class/chapter schema would make the
student app harder to reason about, regardless of who is using the old one.

### What a $50/month budget actually constrains

Extraction dominates cost: one vision call per page, and a 20-page scan is 20
calls before a single card is written. At that budget the daily page limit in spec
§5.6 is not a nicety, it is the thing that keeps the bill at $50.

I will not guess a page price. The plan is: build §5.6's token logging in Phase 2
(`jobs.tokens_in` / `tokens_out` and `ai_logs` are already in the spec's data
model), run one real lecture through it, and derive the daily limit from the
measured cost per page rather than from an assumption. Until that number exists,
Phase 2 ships with a conservative default (30 pages/day/user) plus a global
monthly spend cap that fails closed with a clear message. Image-fingerprint
caching (`source_pages.image_hash`) matters more than it looks: re-scanning the
same slide deck should cost nothing.

### Gemini-only, and what "fallback" then means

With one provider configured, spec §5.4's "switch to the second provider" has
nowhere to go. The provider interface still gets built — it is the Luxor lesson
and it is cheap — but the fallback chain becomes **same provider, different
model**: primary Flash → a second Gemini model on failure → retry with backoff →
a clear "try again" state that never loses the scan. That is a real fallback for
the failure that actually happened at the Luxor demo (one model/endpoint
unavailable), and adding a second vendor later is then a config change, not a
rewrite.

---

## 1. Baseline — verified, not assumed

| Fact | Value | How it was established |
|---|---|---|
| Application Python | 23,072 lines | `wc -l` over all non-test, non-script `.py` |
| Test Python | 13,053 lines, 67 files | same |
| Test functions | 935 defined (27 of them e2e) | `grep -c 'def test_'` |
| **Suite result** | **890 passed, 48 skipped, 0 failed, 17.4s** | `pytest tests/ --ignore=tests/e2e` |
| Coverage | 75% (15,345 statements) | same run, `--cov=.` |
| Blueprints | 16 | `blueprints/*.py` |
| Route registrations | ~180, each auto-aliased under `/api/v1/` | `grep '@bp.route'` + `core/factory.py:529` |
| Tables | 31 across 16 SQL migrations | `migrations/*.sql` |
| Row Level Security policies | **0** | `grep -i 'row level security\|CREATE POLICY\|auth.uid' migrations/` → no matches |

That 890-pass run is the contract for "never break the professor-facing
product." It is fast and it is green today, so there is no excuse for any later
phase to land without it still being green.

---

## 2. Module map

```
app.py                  factory entry; ProxyFix; module-level `app` for gunicorn
core/
  factory.py            all app setup: config, Sentry, rate limits, CSRF, Swagger,
                        Celery, hooks, error handlers, blueprints, migrations, /api/v1 aliasing
  auth.py               JWT create/decode, bcrypt, refresh tokens, token versioning,
                        media tokens, @require_auth / @require_role / @require_super_admin
  database.py           psycopg2 ThreadedConnectionPool, per-request conn on flask.g
  storage.py            Supabase Storage client (upload/signed URL/delete/health)
  cache.py, audit.py, email.py, errors.py, middleware.py, pagination.py, sentry.py
blueprints/             ai, api_docs, auth, chapters, classes, content_import, exercises,
                        flywheel, health, lti, platform, portfolio, sso, superadmin,
                        tenant_admin, users
repositories/           9 modules of parameterised SQL (auth, chapter, class, exercise,
                        flywheel, lti, portfolio, sso, user)
services/
  exercise_generator.py 831 lines — Gemini coding-exercise generation, chunking, dedupe
  code_runner.py        1,118 lines — sandboxed Python/R/SQL execution + test-case runner
  container_runner.py   Docker sandbox driver
  ai_grader.py          Gemini grader for *code* submissions
  content_extractor.py  text out of PDF/TXT/CSV/IPYNB/DOCX
  portfolio_service.py, portfolio_execution_service.py
workers/                celery_app.py (Celery + Redis, 3 queues, beat schedule), tasks.py
migrations/             000–015, numbered SQL, applied by db_migrate.py under advisory lock
templates/, static/     Jinja2 pages + 13,738 lines of vanilla JS + one 6,171-line CSS file
```

---

## 3. Area-by-area verdicts

### 3.1 Authentication and accounts — **REUSE**

`core/auth.py` + `blueprints/auth.py` + `repositories/auth_repository.py`.

What is actually there: **custom JWT auth**, not Supabase Auth. `create_jwt_token`
signs with `SECRET_KEY`; `require_auth` decodes, checks `account_status`, and
compares a `token_version` claim against the DB so a password change or a forced
logout invalidates live tokens. Passwords are bcrypt (`hash_password`, with a
`hash_password_legacy` path still supported). There are refresh tokens, superadmin
impersonation with a 1-hour token, and short-lived **media tokens**
(`create_media_token` / `verify_media_token`) used to serve private files through
the app.

Why reuse: it already does the one thing the student app needs most — an account
that stands on its own. `signup` takes name/email/password, calls
`detect_role_from_email` which **defaults to `student`**, and tenant assignment by
email domain is optional (`tenant_id` is nullable). A student can sign up today
with no professor, no class and no institution. The spec's "accounts and auth,
opened to students without a professor or class" is already true; nothing needs
opening.

Three deltas from the spec:

1. **Magic link does not exist.** Spec §6 says "Supabase Auth, email magic link."
   Reality is password + JWT, with `password_resets` providing a working
   single-use-token-by-email mechanism to model a magic link on. Recommendation:
   **keep the existing JWT system and add a magic-link grant to it** rather than
   introduce Supabase Auth beside it. Two identity systems in one codebase is the
   fastest way to break the professor product, and `FEATURE_EMAIL` is currently
   `False` by default, so email delivery needs switching on either way.
2. JWTs are held in `localStorage` and sent by `authFetch` (`static/js/api-helper.js`).
   Mutating routes carry `@csrf_exempt` because a bearer token in a header is not
   sent by a cross-site form post. That reasoning is written up in
   `docs/security/JWT_CSRF_MITIGATION.md`. Not a Phase 1 problem; do not quietly
   change it.
3. `account_status = 'pending_approval'` is applied to `@myanalytiq.org/.com`
   signups only. Student signups are active immediately.

### 3.2 Data layer and isolation — **REUSE the layer, REJECT the spec's RLS assumption**

`core/database.py` opens a `ThreadedConnectionPool` from `DATABASE_URL` against
Supabase-hosted Postgres (the comments name the Supabase pooler and its port-6543
quirks). Repositories issue parameterised SQL through that pool.

**The finding that matters most in this audit:** there is **no Row Level Security
anywhere**. Zero `ENABLE ROW LEVEL SECURITY`, zero `CREATE POLICY`, zero
`auth.uid()`. Every row-ownership rule in AnalytIQ today lives in Python — the
repository takes a `user_id` or looks up a `professor_id` and filters on it.

This is not a bug, it is an architecture, and the spec is written against a
different one. Spec §6 says "Supabase PostgreSQL with Row Level Security on every
student table" and §7 says "Every student table has `user_id`, with a Row Level
Security rule limiting rows to their owner." **RLS as described cannot protect
anything here**, because the app connects as one privileged role over a direct
Postgres connection, not as an end user through Supabase's PostgREST gateway with
their JWT. A policy keyed on `auth.uid()` would evaluate to NULL and either block
everything or, written permissively, protect nothing.

Two honest options for Phase 1, and Adam should pick one:

- **(A) Enforce ownership in code, consistently and once.** Keep the existing
  pattern but give the student module a single choke point — one helper that
  every student query goes through, which requires `user_id` and fails closed if
  it is missing — and make the spec §12 cross-tenant test suite hammer it. Fits
  the existing codebase exactly; no new infrastructure; the guarantee is only as
  strong as the code review behind it.
- **(B) Add RLS *and* make it real** by giving student requests their own
  low-privilege DB role and setting a per-transaction `SET LOCAL app.user_id`,
  with policies written against that setting rather than `auth.uid()`. Defence in
  depth that survives a buggy query. Costs a connection-handling change in
  `core/database.py` — shared with the professor product, which is the one file
  the "don't break it" rule most wants left alone.

**Recommendation: (A) for Phase 1, with (B) as a Phase 6 hardening item**, and
either way the spec's §7 wording should be corrected so it no longer promises a
protection the deployment does not provide. This belongs in `docs/DECISIONS.md`
as the first entry, because it is exactly the kind of claim that ends up in a
compliance packet or in front of Paul.

Shape notes for the new tables: existing PKs are `VARCHAR(255)` holding
`gen_random_uuid()::text` or a Python `uuid4()`, and `users` is keyed by a
`user_id` string, not the `SERIAL id`. New student tables must reference
`users(user_id)` with `ON DELETE CASCADE` to match. The spec's `id uuid` should
become `VARCHAR(255)` for consistency unless Adam wants a deliberate break.

### 3.3 Storage — **ADAPT**

`core/storage.py` wraps Supabase Storage with `upload_pdf`, `get_pdf_url`
(signed, 1-hour default), `delete_pdf`, `get_presigned_upload_url` (direct
browser→Supabase upload, already used by `GET /api/chapters/upload-url`) and a
health check. Serving is done well: `GET /api/chapters/<id>/access-token` mints a
media token and `GET /api/chapters/<id>/pdf` verifies it, so files are never
linked to directly.

Adapt, not reuse as-is:
- One bucket (`SUPABASE_BUCKET`, default `pdfs`) and a PDF-shaped API. Page
  photos need their own prefix and `image/jpeg` content types — `upload_pdf`
  hardcodes `application/pdf`.
- `upload_pdf` returns `get_public_url(...)`. Whether that URL actually resolves
  depends on the bucket's visibility in the Supabase dashboard, which is **not
  verifiable from this repo**. Spec §5.7 requires private-by-default. *Action for
  Adam: confirm the bucket is private before Phase 1 ships uploads.*
- `SUPABASE_KEY` is documented in `.env.example` as the **service-role key**. It
  bypasses storage policies, which is another reason (A) above is the honest
  description of this system's isolation model.
- The presigned-upload path is worth keeping for the mobile app: phone→Supabase
  direct upload avoids pushing 10 images through the Flask dyno.

### 3.4 The AI grading engine — **the spec's assumption is wrong; ADAPT the pattern, BUILD the grader**

The spec's "What carries over" table says the AI grading engine "grades students'
free-text practice answers against a rubric," and §8.6 says "the existing AnalytIQ
grading engine compares the answer with the rubric and source."

**No such grader exists.** What exists is a *code* grader. `POST
/api/exercises/<id>/grade` takes submitted source code, and:

- if the exercise row has stored test cases → `run_test_cases()` executes the
  student's named function against fixed inputs in the sandbox and scores by
  pass count. `graded_by: "tests"`.
- otherwise → `run_code()` captures stdout/stderr and `services/ai_grader.py`
  asks Gemini for `correctness_score` (0–70) + `quality_score` (0–30) + two to
  three sentences of feedback. `graded_by: "ai"`.

There is no rubric column, no free-text path, no `source` comparison. `rubric`
appears in the spec's `exercises` table and nowhere in the code.

What genuinely carries over is **the shape of the thing**, and it is a good shape
that the spec should keep: *deterministic scoring first, AI only when code
cannot decide, and record which one did it.* That maps one-to-one onto spec §8.6
— MCQ by exact match, numeric by tolerance, short answer by AI — and the
`graded_by` field already exists in the response contract and in the spec's
`attempts` table. Reuse the pattern, the JSON-only prompt discipline
(`responseMimeType: application/json`, fence-stripping, score clamping), and the
timing/logging habits in `ai_grader.py`. Write the rubric grader as new code.

Correct the spec's carry-over table before Phase 4 so nobody plans around a
rubric grader that was never built.

### 3.5 Content generation — **ADAPT (high-value reuse of the hard parts)**

`services/exercise_generator.py` is the most valuable file in the repo for this
pivot, and also the one most specific to the old product.

Reusable, nearly as-is:
- `_split_into_chunks_with_offsets()` — overlapping chunks that snap back up to
  300 chars to the nearest `\n\n`, returning offsets so callers can report how
  much was processed. Spec §8.2 wants heading-based ~1,500-word chunks; this is
  character-based, but the boundary-snapping and offset bookkeeping are the
  fiddly parts and they are already done and tested.
- `_jaccard_similarity()` + `_dedupe_exercises()` — deterministic near-duplicate
  removal at a 0.6 threshold, no LLM call. Spec §8.4 needs exactly this.
- `PROMPT_TEMPLATE_VERSION` + prompt files versioned so the flywheel can measure
  whether a prompt change helped. Spec §8 wants versioned prompts in `/prompts`.
- `_extract_partial_exercises()` — salvages items from a truncated JSON response.
- Bounded concurrency (`ThreadPoolExecutor`, 4 chunks at a time).
- `_ExerciseList`, a `list` subclass carrying a `content_warning` attribute so a
  new return value did not break existing callers. Worth imitating.

Not reusable:
- The prompt is a *coding-exercise* prompt: detect the language, one concept per
  exercise, define a named function, comment every line, 5–10 lines. Flashcards
  and cloze cards need entirely new prompts.
- **Gemini is hardcoded.** `_call_gemini_generate` builds a
  `generativelanguage.googleapis.com` URL directly. Same in `ai_grader.py` and
  `blueprints/ai.py`. There is no provider interface and no fallback — which is
  precisely the Luxor failure the spec's §5.4 is a reaction to. `extract_pages` /
  `generate_items` / `grade_answer` is all new work.
- **No source grounding.** Nothing stores the sentence a generated item came
  from; there is no `source_quote` and no validator. The spec's §5.2 /
  §8.4 grounding check — the thing that makes "grounded, not invented"
  a product feature rather than a slogan — is **entirely new**.

One live issue to inherit knowingly: `_TRUNCATION_LIMIT = 10_000` characters, and
the chunking that fixes it sits behind `FEATURE_PDF_CHUNKING`, which **defaults to
`False`**. So in production today a long chapter is silently cut at 10k chars.
The student app must not ship with that flag off for its own pipeline.

Worth reusing wholesale: `blueprints/ai.py`'s `_CircuitBreaker` (opens after N
consecutive failures, auto-resets after a recovery window). That is half of the
spec's §5.4 fallback behaviour, already written.

### 3.6 Content extraction — **LEAVE ALONE, build the vision path new**

`services/content_extractor.py` dispatches on extension and pulls plain text from
PDF/TXT/CSV/IPYNB/DOCX; PDFs go through `pypdf`.

It cannot do what the new product is built on:
- **No OCR and no vision.** On an image-only PDF it logs "PDF appears to be empty
  or contains only images" and returns `None`. A photograph of a lecture slide —
  the primary input of the student app — is unreadable by this module.
- **No page numbers.** `_extract_pdf` joins pages with `\n\n` and discards the
  index. The spec needs `source_pages.page_no` on every page and a "see source
  page" link.
- No formulas, no LaTeX, no table structure, no confidence score, no diagram
  notes.

Leave it alone — the professor PDF-upload path depends on it. Build
`extract_pages` as a new vision-model service. The one piece worth lifting is the
size-guard pattern (`max_size_mb`, raising `ValueError` early).

### 3.7 Background jobs — **REUSE, and deviate from the spec**

Spec §6 says "RQ worker plus a Redis instance on Render." The repo already runs
**Celery** on Redis: `workers/celery_app.py` with JSON serialisation, UTC, a
300s hard / 240s soft task limit, `task_acks_late`,
`task_reject_on_worker_lost`, three routed queues (`pdf_processing`, `ai_tasks`,
`emails`), a beat schedule, and a `DatabaseTask` base class in `workers/tasks.py`
that manages its own connection and has an `on_failure` hook. `render.yaml`
already defines the worker service. `GET /api/tasks/<task_id>` already exposes
task status for polling, which is exactly the spec §5.5 "status the app checks."

**Recommendation: keep Celery. Do not add RQ.** Two brokers and two worker
process types on one Redis for no functional gain, against a stack that is
deployed and tested, is a bad trade. This is a deliberate, documented deviation
from the spec — first entry candidate for `docs/DECISIONS.md`.

One flag to know: `FEATURE_ASYNC_TASKS` defaults to `False`, and CI runs with it
off. The student pipeline cannot work synchronously (a 20-page scan will blow
past any request timeout), so the student module must either force the async path
for its own jobs or Adam must turn the flag on globally — which changes professor
behaviour and therefore needs its own decision.

### 3.8 Deployment — **REUSE**

`render.yaml`: a `web` service (`gunicorn -c gunicorn.conf.py app:app`,
health check `/api/health`) and a `worker` service, both Python 3.11.9.
`preDeployCommand: python db_migrate.py` applies migrations once per deploy and
exits non-zero to block a bad deploy; `RUN_MIGRATIONS_ON_BOOT` (default `True`)
also runs them at startup under a Postgres advisory lock. Cloudflare caching
rules are documented in comments. Secrets are `.env` locally, Render env vars in
production; `.env.example` lists every variable with no values, exactly as spec §6
requires.

Note: `render.yaml` pins Python 3.11.9 while spec §6 says Python 3.12 and
`.python-version` says 3.11. Not urgent; flagging so the spec and the deploy do
not drift further apart.

New student tables go in `migrations/016_student_*.sql`, idempotent
(`IF NOT EXISTS`), matching the existing convention.

### 3.9 Tests — **REUSE as the safety net**

Three tiers under `tests/`: `unit/` (mock-heavy, no DB), `integration/`
(opts into a real Postgres via `TEST_DATABASE_URL`), `e2e/` (excluded from CI).
`tests/conftest.py` pins `DATABASE_URL` to a placeholder *at conftest import* so
a developer's `.env` can never point the suite at production — a good habit to
preserve.

CI (`.github/workflows/ci.yml`) gates on: flake8, `black --check`, pytest with
coverage, bandit at MEDIUM+ severity, and `pip-audit` against
`requirements.txt`. mypy runs with `continue-on-error: true`. Postgres 14 and
Redis 7 are provided as services, and the integration tier proves `migrations/`
can build the schema from empty on every run.

This is the mechanism that enforces "never break the professor product," and it
is strong enough to rely on. Two gaps to close as student work lands: the e2e
tier is not in CI, and CSRF is disabled across the suite
(`FEATURE_CSRF: False`), so no test exercises the protection the production
default (`True`) turns on.

### 3.10 Deliberately out of scope — **LEAVE ALONE**

LTI 1.3 (`blueprints/lti.py`, 1,052 lines), SSO/OIDC, superadmin, tenant admin,
the portfolio feature, and the Docker sandbox (`services/code_runner.py` +
`container_runner.py`, 1,118 + 217 lines) are all professor/institution
machinery. The student app touches none of it. Do not refactor any of it in
service of the pivot.

The **flywheel** (`blueprints/flywheel.py`, `repositories/flywheel_repository.py`,
`exercise_generation_events` / `exercise_outcome_events` /
`exercise_quality_scores`, and the 6-hourly `compute_exercise_quality_scores`
task) is the exception worth a second look: it already links a generated item to
how students performed on it, which is the measurement the spec's §11 card-quality
and accuracy targets need. Do not wire into it in Phase 1, but read it before
building student analytics in Phase 6.

---

### 3.11 The chat bot — **REUSE** (Adam: keep it)

Three parts, all worth keeping:

- `POST /api/ai/chat` (`blueprints/ai.py`) — an authenticated server-side Gemini
  proxy. The API key never reaches the browser, the model id is validated against
  a `gemini-` prefix allowlist, per-user rate limits are 20/minute and 100/hour
  keyed on `g.user_id`, and the `_CircuitBreaker` opens after 5 consecutive
  failures and half-opens after 60 seconds. `GET /api/ai/models` lists
  chat-capable models with a 5-minute cache.
- **Conversation persistence** — `conversations`, `conversation_messages`,
  `ai_agent_digest` and `ai_agent_memory` tables with a full CRUD API under
  `/api/users/conversations`, plus `/api/users/ai-digest` and
  `/api/users/ai-memory`. Chat history, a running digest and long-term memory per
  user already exist and are already scoped by `user_id`.
- The front end — `static/js/ai-agent.js` (649 lines), wired into
  `code-assistant.html` and `practice-playground.html`.

One thing to change deliberately: the agent's persona. The class is literally
`CodeWriterAgent` and its job is writing code. In the student app the same
plumbing should carry a **study tutor** — explain this card, why does this step
work, what am I getting wrong — not a code writer.

And one design point that needs a ruling, because it is the same trap spec §3
criticises Photomath for: an ungrounded chatbot sitting next to a scanned problem
is an answer-copying machine, and it would undo "try it first" and the
one-step-at-a-time reveal. Recommendation: the tutor gets the page text and the
card as context, is instructed to explain rather than solve, and while a "try it
first" attempt is open it declines to give the final answer. Same grounding
discipline as the cards (§5.2), applied to conversation.

### 3.12 UI and style — **REUSE the design system, build mobile layouts on top** (Adam: keep my look)

This is more reusable than the spec assumed. `static/css/styles.css` is 6,171
lines but it is not a pile of ad-hoc rules: it opens with a reset and a `:root`
block of **99 design tokens** — colour palette, semantic status colours, badge
colours, `--bg-*` / `--text-*` / `--border-color`, `--font-family`, `--font-mono`,
a `--font-size-xs…xl` scale, `--line-height-*`, a `--radius-*` scale and
`--container-max-width`. There are already 13 media queries, including
`max-width: 768px` breakpoints and a `prefers-reduced-motion` block.

So "keep my style, make it a phone app" is a real reuse story:

- **Token layer: reuse verbatim.** The student stylesheet consumes the same
  custom properties, so the student app is the same product by construction and a
  future palette change moves both.
- **Layouts: new, mobile-first.** The existing page CSS is desktop-first with
  mobile overrides bolted on, which is the wrong direction for one-thumb use with
  large tap targets (spec §9). Write `static/css/student.css` mobile-first against
  the existing tokens. Do not try to retrofit the desktop sheets.
- **`base.html`: do not touch.** A separate `student-base.html` carrying the
  mobile viewport, the PWA manifest link and the student nav. Shared `base.html`
  edits are how a frozen product gets accidentally unfrozen.
- **JS: house style.** `authFetch`/`window.API_BASE` (`api-helper.js`),
  `api-client.js`, `ui-states.js` (`showLoading`/`showEmpty`/`showError`) and
  `offline-detector.js` are the existing conventions and all four are directly
  useful — `offline-detector.js` especially, for a phone on a train. New student
  pages follow the documented load order in `base.html` rather than inventing a
  second pattern.

What is still genuinely new: the bottom tab bar, the camera capture screen and
page-thumbnail strip, the card-flip review interaction, safe-area insets for
notched phones, and the PWA shell in Phase 5. None of that conflicts with keeping
the look.

### 3.13 Solve mode scope — **general math** (Adam: general math too)

Widens Phase 4b beyond the spec's finance/stats default. SymPy carries general
symbolic and numeric math (`sympify`, `solve`, `diff`, `integrate`, unit-aware
arithmetic); finance stays as named Python functions (NPV, IRR, regression,
probability) because those are the ones where a plain SymPy expression is the
wrong tool and where the first audience's problems actually live.

The verification rule in spec §8.5 does not change and must not be relaxed for
generality: every step's expression is computed in code, the computed value wins
where it differs from the AI's, and `solutions.verified` is true only when every
step computes. A problem type SymPy cannot verify should come back **unverified
and labelled as such**, not silently trusted — that is the difference between
this and a chatbot guessing at algebra.

---

## 4. Where the spec and the code disagree

The spec says it describes the target and makes no assumptions about the current
code. These are the places where it nonetheless does, and each one should be
corrected in the spec rather than silently worked around.

| Spec says | Reality | Resolution |
|---|---|---|
| §Carry-over, §8.6: grading engine scores free-text against a rubric | Grades **code**, via test cases or Gemini-on-output. No rubric anywhere | Correct the spec. Reuse the deterministic-then-AI pattern; build the rubric grader |
| §6: Supabase Auth, email magic link | Custom JWT + bcrypt + refresh + token versioning | Keep JWT; add magic link to it. Do not introduce a second identity system |
| §6, §7: Supabase Postgres **with RLS on every student table** | Direct psycopg2 pool as a privileged role; **0 RLS policies**; isolation is in Python | Decide §3.2 (A) or (B). Correct the spec's §7 wording either way |
| §6: RQ worker plus Redis | Celery on Redis, deployed, with queues, beat and a status endpoint | Keep Celery. Record the deviation |
| §6: Jinja + **HTMX + Alpine.js + Tailwind** | Jinja + 13.7k lines vanilla JS + one 6.2k-line CSS file. None of the three present | **Settled: none of the three.** Keep the existing design system and house style, mobile-first on top of its 99 tokens. Correct the spec's §6 row. See §3.12 |
| §6: Python 3.12 | `render.yaml` and `.python-version` say 3.11 | Align, cheaply, whichever way |
| §Carry-over: "content-to-exercise logic, if it exists — confirm in Phase 0" | **Confirmed: it exists**, and the chunking/dedupe/prompt-versioning parts are genuinely reusable. The prompts and the Gemini coupling are not | Reuse the plumbing, replace the prompts, wrap the provider |
| §5.3: installable web app, camera via browser | No manifest, no service worker, no PWA anything | All new in Phase 5, as the spec already plans |
| §6: FSRS via py-fsrs; SymPy | Neither present; no spaced repetition of any kind | All new, as the spec already plans |

---

## 5. Reuse plan

Spec §1: "Shared code moves into a shared package only where Phase 0 shows it's
safe." Here is what Phase 0 shows.

**Safe to share immediately** — stable, well-tested, no professor-specific
behaviour:

| Module | Used by the student app for |
|---|---|
| `core/auth.py` | the whole auth stack; `@require_auth` unchanged; media tokens for serving page images |
| `core/database.py` | the connection pool and per-request connection |
| `core/audit.py`, `core/errors.py`, `core/pagination.py`, `core/response_helpers.py`, `core/cache.py` | audit trail, error envelopes, paging, caching |
| `workers/celery_app.py` + `DatabaseTask` | the job queue; add student queues alongside the existing three |
| `db_migrate.py` | schema changes |
| `blueprints/ai.py::_CircuitBreaker` | lift into the new provider interface |
| `blueprints/ai.py` chat proxy + `/api/users/conversations`, `ai-digest`, `ai-memory` | the chat bot, re-personed as a study tutor (§3.11) |
| `static/css/styles.css` `:root` token block (99 tokens) | the student stylesheet consumes the same tokens, so the look stays Adam's (§3.12) |
| `static/js/api-helper.js`, `api-client.js`, `ui-states.js`, `offline-detector.js` | the front-end conventions: `authFetch`, loading/empty/error states, offline banner |

**Copy, do not share** — the student version will diverge and coupling them would
drag the professor product along:

| Module | Why |
|---|---|
| `services/exercise_generator.py` chunk/dedupe helpers | lift `_split_into_chunks_with_offsets`, `_jaccard_similarity`, `_dedupe_exercises` into a new `services/student/` module. **Revised (§0):** with the professor product frozen, extracting them into a shared helper module and having the old generator import them is now acceptable and is the cleaner option. Either way the original's *behaviour* stays as-is so the existing tests keep passing |
| `services/ai_grader.py` | reuse the shape, not the file |
| `core/storage.py` | needs image content types and a student path prefix; extend with new functions rather than changing `upload_pdf`'s signature |

**Do not touch:** LTI, SSO, superadmin, tenant admin, portfolio, code runner,
container runner, `base.html`, and every existing template and per-page JS file.
(The chat bot is no longer on this list — see §3.11.)

**New, with no antecedent in the repo:** vision page extraction, the provider
interface and fallback, source-quote validation, flashcards, FSRS scheduling,
SymPy verification and the solve pipeline, two-mode capture UI, the mobile-first
student stylesheet and `student-base.html`, PWA shell, daily usage limits and the
spend cap, image-fingerprint caching, and the tutor's grounding rules.

So: roughly the auth/data/jobs/deploy *floor* is reusable and that is a real head
start, but every piece of the actual product loop — read a photo, ground a card,
schedule a review, verify a number — is new. The spec is right that the pivot
reuses the backend; it would be wrong to plan as if generation were mostly done.

---

## 6. Risks — revised for a frozen professor product

Adam's answer to spec §15 Q1 (frozen, not in use) takes the top risk off the
table: no live user can be harmed by a regression in the professor paths. The
remaining risks are about **losing the ability to tell whether something broke**,
which still matters, because the 890-test suite is the only description of how
this system is supposed to behave.

| Risk | Why it still matters | Containment |
|---|---|---|
| Letting the test suite go red and leaving it red | once it is red, it stops being a signal, and nothing else in the repo tells you a refactor went wrong | every phase ends with 890 passing; a test that must change gets a `BUILD_LOG.md` line saying why |
| Refactoring `exercise_generator.py` | its chunking fix sits behind `FEATURE_PDF_CHUNKING` mid-flight; a careless extraction loses the fix, not just the old behaviour | extract helpers without changing behaviour; `test_exercise_generator.py` (627 lines) must stay green |
| Changing `core/database.py` for real RLS (§3.2 option B) | touches every query in the app | **now much cheaper** with nothing live. If taken, land it as its own commit with the full suite green, not mixed into feature work |
| Flipping `FEATURE_ASYNC_TASKS` / `FEATURE_PDF_CHUNKING` / `FEATURE_EMAIL` globally | CI currently runs with the first two off, so the on-paths are less exercised than they look | flip them, then make CI run with them on, so the configuration that ships is the one that is tested |
| `/api/v1` auto-aliasing | `register_api_versioning` aliases every `/api/*` route; registering student routes under `/api/` would silently create two URLs for each | register student routes at `/api/v1/student/...` |
| Migration 016 | an `ALTER` on a shared table is hard to unpick later | student tables only; any change to an existing table gets its own `DECISIONS.md` entry |
| Editing `base.html` or `styles.css` layout rules | shared by every existing page; breakage is invisible until someone opens one | `student-base.html` + `student.css`; touch the `:root` token block only to *add* tokens |

---

## 7. Still open

Q3 (frontend stack) and Q6 (feature flags) are answered by §0. These four are not.

1. **The isolation model — the one real blocker.** Option (A) ownership enforced
   in code behind a single choke point, or (B) a low-privilege DB role with
   `SET LOCAL app.user_id` and policies written against it?
   **Revised recommendation:** the audit originally said (A), because (B) meant
   touching `core/database.py` under live professor users. That constraint is
   gone. (A) is still faster to a working app and is how the whole codebase
   already works; (B) is the only version that makes spec §6/§7's RLS claim true
   and survives a buggy query. My call: **(A) in Phase 1 with the cross-account
   test suite written first, and (B) scheduled rather than vaguely deferred** —
   it is cheap now and expensive once there is student data in the table.
   Adam's call either way, because it decides what AnalytIQ may claim in writing.
2. **Is the Supabase bucket private today?** Still not answerable from the repo —
   it is a dashboard setting. Spec §5.7 depends on it and `upload_pdf` currently
   returns `get_public_url(...)`, which would be a public link if the bucket is
   public. Needs 30 seconds in the Supabase console before Phase 1 ships uploads.
3. **Magic link, or email + password?** Password works today and needs no mail
   configuration; magic link is in the spec and is friendlier on a phone, and
   `FEATURE_EMAIL` is off so it needs mail set up first. Recommendation: **ship
   Phase 1 on the existing password flow** so nothing is blocked on email
   delivery, and add the magic-link grant in Phase 5 with the rest of the mobile
   polish. The spec's §6 row gets corrected either way.
4. **When does short-answer grading land?** It is net-new (§3.4). Recommendation:
   Phase 4 ships MCQ and numeric, both scored in code, which is most of the
   practice loop and needs no AI grader at all; the rubric grader follows as 4c.
   That keeps the §12 test "numeric grading accepts answers within tolerance"
   achievable early and keeps AI spend down while the budget is unmeasured.

---

## 8. Phase 1 readiness

Ready: the connection pool, the migration runner, auth and `@require_auth`,
Celery + Redis + the task-status endpoint, Supabase Storage with presigned
uploads and media-token serving, Render web + worker, and a 890-test green suite
to regress against.

Also ready, now that §0 has settled them: the chat bot (reuse as-is, re-personed),
the design system (reuse the token layer), Gemini as primary provider, and the
name.

Blocked on an answer: the isolation model (§7 Q1) and the bucket-privacy
confirmation (§7 Q2). Both gate the Phase 1 "another account can't read them"
acceptance test, so Phase 1 should not start before Q1 is settled. Q3 and Q4 have
working recommendations and do not block.

Not started, correctly: everything in §5's "new" list.

---

## 9. Status

Phase 0 is complete, and revised once with Adam's answers to spec §15 (§0 above).
No existing code has been changed.

`docs/DECISIONS.md` and `docs/BUILD_LOG.md` are still **not** created. The eight
rulings in §0 are real decisions and are ready to be written up, but the first
entry belongs to §7 Q1 (the isolation model), and writing the file without it
would mean recording the easy decisions and leaving out the one that matters. Both
files get created at the start of Phase 1, with §0 and the Q1 ruling as their
opening entries.

Per spec §16: **awaiting approval of this audit and the reuse plan in §5, plus a
ruling on §7 Q1, before any Phase 1 work begins.**
