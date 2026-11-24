# Gap audit — 2026-11-24, after Phase 4c

A sweep of the whole repository looking for what is missing, inconsistent or
quietly broken, rather than for what to build next. Written after Phase 4c was
merged into the branch and CI went green.

Everything below was **checked, not inferred**. Where a finding is "it works
but it contradicts the stated design", it says so rather than being dressed up
as a bug. Where I caused the gap myself, it says that too.

**Scope:** 33.6k lines of application Python across 92 files, 18.6k lines of
test across 89, 15.2k lines of JavaScript, 6.8k of CSS, 36 templates, 22
migrations, 28 documents.

**Not a finding:** the frozen professor product still renders (`/`, `/home`,
`/login`, `/signup`, `/portfolio`, `/api/health` all 200) and the full suite is
1542 passing, 0 failing. Adam's hard constraint holds.

---

## Severity 0 — found while fixing the above, and worse than any of them

### G-0. Solve mode could not work against a real database — **FIXED 2026-11-24**

`student_sources.status` has `CHECK (status IN ('uploaded', 'extracting',
'generating', 'ready', 'failed'))` from migration 016. Phase 4b's
`start_solve` writes:

```sql
UPDATE student_sources SET status = 'solving' ...
```

`'solving'` is not in that list. Against a real database the UPDATE raises
`check_violation`, the transaction aborts, and `POST /sources/<id>/solve`
returns a 500. **Solve mode — the whole of Phase 4b — could not work in
production.** Verified directly against Postgres before fixing.

Nothing caught it, and the reason matters more than the bug. Every route test
mocks the cursor, and a `MagicMock` accepts any SQL you hand it. The Phase 4b
integration tests inserted rows directly rather than going through the route.
So 1,542 passing tests said nothing about whether the SQL was valid.

Fixed by migration 022. The guard against a repeat is
`core.student_db.SOURCE_STATUSES` — one declared list the application writes
from, which `_set_source_status` enforces at the call site — plus
`tests/integration/test_student_source_status.py`, which reads the live CHECK
constraint and asserts it matches that list **in both directions**, so the
next divergence fails in CI. Demonstrated: reverting the constraint to its
016 form fails 3 of those 9 tests.

---

## Severity 1 — a student hits this today

### G-1. The "Decks" tab goes to the wrong product — **FIXED 2026-11-24**

`templates/student/_base.html` puts three tabs on **every** student screen:
Home, Scan, Solve, Decks. `templates/student/sources.html` does not exist, so
`/student/sources` falls through `register_frontend_routes`' final
`render_template("index.html")` and serves the **professor platform's desktop
home page**.

Verified by request: every other student path returns the student shell;
`/student/sources` returns `<title>AnalytIQ - Data Analytics Learning
Platform</title>` with no `.stu-shell` in the body.

A quarter of the navigation, on every screen of the mobile app, leaves the
mobile app. This is the single most visible defect in the student product.

**Fix:** build `templates/student/sources.html` — the list of scans with their
status and deck counts. The API it needs (`GET /api/v1/student/sources`)
already exists and is tested.

### G-2. Nothing can trigger the marking backfill I built an hour ago — **FIXED 2026-11-24**

Phase 4c added `POST /api/v1/student/attempts/<id>/mark` and
`GET /api/v1/student/attempts/unmarked` so that short answers saved before
marking existed — and any saved since when the daily cap was hit or a model was
down — can be marked later. **No screen calls either endpoint.**

So the backfill exists, is tested, and is unreachable. Every short answer
already in the table stays unmarked forever from the student's point of view.

My gap, made in the phase that just merged. The honest description of Phase
4c's completeness is "marking works for new answers; the recovery path is
API-only".

**Fix:** a section on the practice screen, or on the deck screen, listing
unmarked answers with a "mark this" button.

---

## Severity 2 — works, but contradicts a decision we wrote down

### G-3. `solve_problem` is not routed to the student queue — **FIXED 2026-11-24**

`workers/celery_app.py` routes `extract_source` and `generate_source` to
`student_extract`, with a comment citing D-007: student work must not sit
behind professor work. `workers.student_tasks.solve_problem` is **not in
`task_routes`**, so it falls to the default `celery` queue.

It runs — `celery` is in the worker's `-Q` list — so this is not the Phase 0
bug repeating. It is the newest task not inheriting the isolation the other two
were given on purpose. A backlog of professor PDF jobs would delay a student's
solve.

**Fix:** one line in `task_routes`.

### G-4. `student_ai_logs` is a dead table — **FIXED 2026-11-24**

Created in migration 016, given an RLS policy in 017, asserted in the isolation
test — and **nothing in the application ever writes to it**. Verified by
searching every `INSERT INTO` / `UPDATE` across `blueprints/`, `workers/`,
`services/` and `core/`: it is the only one of the 13 student tables with no
writer.

Per-job token totals *are* recorded (`student_jobs.tokens_in` / `tokens_out`),
which is what D-007 actually needs to set the page limit from a measured cost.
So nothing is blocked. But the table implies a per-call audit trail that does
not exist, and the next person to ask "what did this cost?" will query it and
get nothing.

**Fix:** either write to it from `call_with_fallback`, or drop it and say in
DECISIONS that job-level totals were enough.

### G-5. Write endpoints that spend money have no rate limit — **FIXED 2026-11-24**

Ten student write routes carry no `@rate_limit`. Most are cheap. One is not:

```
POST /api/v1/student/exercises/<id>/attempt
```

Since Phase 4c this makes a Gemini call per request. The daily cap (D-034)
bounds the spend, but a rate limit is the first line and every other
AI-spending student route (`/extract`, `/generate`, `/solve`, `/mark`) has one.
`/attempt` is the odd one out, and it is the one students hit most.

**Fix:** `@rate_limit("60 per hour")` to match its siblings.

---

## Severity 3 — observability and docs

### G-6. A failed migration at boot is a log line nobody reads — **FIXED 2026-11-24**

`core/factory.py::run_migrations` wraps the whole run in
`except Exception: logger.warning(...)`. I saw it fire in this very session:

```
Startup migration runner failed: argument of type 'NoneType' is not iterable
```

— and the app started normally.

This is **less bad than it looks**, because `render.yaml` sets
`preDeployCommand: python db_migrate.py`, and that CLI exits non-zero on
failure, so a broken migration blocks the deploy. The gap is that
`RUN_MIGRATIONS_ON_BOOT` still defaults to `True` and render.yaml does not set
it false, so every worker boot *also* migrates, through the path that swallows
errors. The docstring in `db_migrate.py` already says to turn it off once the
deploy step exists. It exists.

**Fix:** set `RUN_MIGRATIONS_ON_BOOT=false` in render.yaml, and consider
reporting pending migrations from `/api/health` — nothing does today.

### G-7. The student schema is absent from the schema reference — **FIXED 2026-11-24**

`docs/DATABASE_SCHEMA.md` documents 45 tables. **None of the 13 `student_*`
tables are among them** — its only matches for "student_" are
`class_students.student_id` from the professor product. Four migrations
(016, 018, 019, 020, 021) of student schema are undocumented there.

### G-8. `docs/AUDIT.md` still reads as though nothing has been built

Its §9 says *"awaiting a go-ahead on the Phase 1 plan before any Phase 1 code
is written"*. That was true when written and is five phases stale. It is a
legitimate historical snapshot, but a reader opening it first — which its name
invites — would conclude the student app does not exist.

**Fix:** a dated pointer at the top to BUILD_LOG.md for current state.

### G-9. 36 env-backed settings are undocumented in `.env.example`

Including every `SANDBOX_CONTAINER_*` (eleven of them, which govern how
untrusted student code is executed), all six `RATE_LIMIT_*`,
`BCRYPT_LOG_ROUNDS`, `DB_POOL_*` and `RUN_MIGRATIONS_ON_BOOT`. These are real
`os.getenv` reads with defaults, so the deployment works; but the file that is
supposed to be the inventory of what can be configured is missing a third of it.

### G-10. The README does not mention the student app

Zero matches for "mobile", "flashcard" or "student app". The repository
description on GitHub also still describes only the professor product.

---

## Severity 4 — test and structure debt

### G-11. `workers/student_tasks.py` is 59% covered — **FIXED 2026-11-24 (59% \u2192 78%)**

The least-covered module in the student stack, and the one that spends money.
Uncovered: most of `generate_source` (lines ~430–544) and much of
`solve_problem`'s body (~637–709). Both are the happy paths of background jobs,
exercised end-to-end nowhere.

For contrast the rest of the stack: `rubric.py` 99%, `scheduling.py` 99%,
`generate.py` 98%, `grading.py` 96%, `chunk.py` 95%, `finance.py` 94%,
`validate.py` 94%, `extract.py` 91%, `provider.py` 89%, `solve.py` 83%,
`usage.py` 80%, `student_db.py` 76%, `blueprints/student.py` 92%.

### G-12. No end-to-end test touches the mobile app

`tests/e2e/` has four flows, all professor-product. The "student" in
`test_signup_flow.py` is a class-enrolled student, not a mobile user. There is
no test that scans → extracts → generates → reviews as one journey.

### G-16. `.stu-btn` on an `<a>` rendered as an underlined link — **FIXED 2026-11-24**

Found by screenshotting the new Decks screen: its "Scan new pages" action
rendered as underlined link text, not a button. `.stu-btn` never reset
`text-decoration`, so every `<a class="stu-btn">` inherited the global
underline.

Systemic, not new: "Back home" on both the review and practice screens has
looked like this since Phase 4. One declaration in `.stu-btn` fixes all four,
verified by reading computed style on each screen.

### G-13. Two products share the `student-` JavaScript prefix

`static/js/student-class.js` and `student-classes.js` belong to the **frozen
professor product** (a student enrolled in a professor's class).
`student-home/scan/deck/review/practice/check/solve.js` belong to the **new
mobile app**. Same prefix, different products, no signal in the filename.

A trap for whoever edits the wrong one. Renaming the mobile set to `stu-*`, to
match the CSS convention already in use, would remove it.

---

## Product gaps, not defects

### G-14. A student still lands on the professor platform after login

`static/js/auth.js` sends every account to `/home` — the desktop platform page
— regardless of role. A student reaches the mobile app only by finding the
Study card in the nav grid (D-027).

That is what D-027 decided, and during a transition it is defensible. It is
worth naming because the product is now "a student mobile app" and the default
experience of signing up for it is still the old one.

### G-15. Courses and profile have APIs but no UI

`GET/POST /api/v1/student/courses` and `GET/PUT /api/v1/student/profile` are
built, tested, and called by nothing. `student_sources.course_id` exists and
can never be set from the app, so every scan is uncategorised. There is no
settings screen, so `display_name` and the daily-limit figures are invisible.

---

## What is NOT wrong

Checked and clean, so that a future reader does not re-check them:

- **No secrets in tracked files.** A scan for API-key, private-key, JWT and
  connection-string shapes across every tracked file found nothing. Only
  `.env.example` is tracked.
- **One TODO in 33.6k lines**, and it is inside a string literal in
  `code-assistant.js`.
- **No stubs left in the student stack.** `provider.grade_answer` was the last
  one and Phase 4c implemented it.
- **The unauthenticated image route is sound.** `/pages/<id>/image` has no
  `@require_auth` by design: the media token *is* the credential, it is scoped
  to one page id, it expires in minutes, and the row is still read inside the
  owner's RLS scope.
- **`preDeployCommand` is correctly wired** to the migration CLI that exits
  non-zero.
- **Every other student route requires auth**, and RLS covers all 13 tables
  with the no-WHERE-clause proof tests.
