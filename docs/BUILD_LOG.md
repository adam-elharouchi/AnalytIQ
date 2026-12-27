# Build log

Dated entries: what was built, what broke, how it was caught and fixed.
Newest last. Per `AnalytIQ_Mobile_Spec.pdf` §13.

---

## 2026-11-23 — Phase 0: audit

**Built.** `docs/AUDIT.md` — a read of every module in `app.py`, `core/`,
`blueprints/`, `services/`, `repositories/`, `workers/`, `migrations/`,
`templates/`, `static/` and `.github/workflows/`, with a reuse / adapt /
leave-alone verdict for each area. No existing code was changed.

**Baseline recorded.** The suite was run on a clean checkout before anything
else, because "never break the professor-facing product" needs a number behind
it:

```
pytest tests/ --ignore=tests/e2e
890 passed, 48 skipped, 0 failed, 17.4s, 75% coverage (15,345 statements)
```

Every later phase ends with that still green. Coverage artifacts from the run
were deleted; the tree was left clean.

**What the audit turned up that the spec did not expect.** Five things, each now
a correction to the spec rather than a surprise waiting in Phase 3:

1. The "AI grading engine" grades *code*, not free-text against a rubric. No
   rubric column exists anywhere. → D-011
2. There are **zero** Row Level Security policies. Isolation is entirely in
   Python, over a pooled connection as one privileged role, so the spec's
   `auth.uid()`-style RLS could not have worked. → D-002
3. Auth is custom JWT + bcrypt, not Supabase Auth — but students can already
   sign up with no professor or class. → D-003
4. Celery, not RQ, is already deployed with queues, beat and a status endpoint.
   → D-001
5. No HTMX/Alpine/Tailwind, no PWA, no FSRS, no SymPy, and no source grounding
   of any kind. → D-004

**Nothing broke.** Phase 0 changed no code, so there was nothing to break. Two
dependency-install wrinkles on this machine, neither a repo problem: a
Debian-installed `blinker` could not be uninstalled (worked around with
`--ignore-installed blinker`), and `conan` in the base image wants
`python-dateutil<3` while the project pins 4.0.0 — unrelated to AnalytIQ and
harmless here.

**Decided afterwards.** Adam answered all six of spec §15's questions and added
two directives (keep the chat bot; keep the current UI and style, adapted to the
phone). Recorded as D-001 through D-011. The audit was revised with a §0
recording them and with the verdicts they changed — notably that the professor
product is frozen and unused, which relaxes the containment rules the audit was
originally written under.

**Next.** Phase 1 (student blueprint, data model, migrations, isolation, private
storage, upload API) is unblocked and awaits a go-ahead on its plan.

---

## 2026-11-23 — Phase 1: foundation

**Built.** The student module's floor: schema, isolation, storage and the
capture API. Seven new files, two existing files touched.

| File | What it is |
|---|---|
| `migrations/016_student_schema.sql` | all 13 student tables from spec §7 |
| `migrations/017_student_rls.sql` | the `student_api` role, grants, RLS and one policy per table |
| `core/student_db.py` | `student_cursor()` — the single choke point every student query goes through |
| `blueprints/student.py` | 13 routes under `/api/v1/student` |
| `core/storage.py` | *appended* student image/PDF functions; no existing signature changed |
| `core/factory.py` | *two lines* registering the blueprint |
| `tests/integration/test_student_isolation.py` | 23 tests, the isolation proof |
| `tests/unit/test_student_routes.py` | 39 route tests |
| `tests/unit/test_student_db.py` | 18 choke-point tests |

**Tests.** Run against a real PostgreSQL 16 instance, not mocks:

```
baseline, before this phase   890 passed,  48 skipped
after, no database            951 passed,  71 skipped
after, CI conditions         1012 passed,  10 skipped, 0 failed, 19.7s
```

black clean, bandit clean at MEDIUM+ on the new files. The professor product's
tests all still pass.

**The acceptance criterion, and how it is actually tested.** Spec §10 asks that
"another account can't read them." Asserting that `SELECT … WHERE user_id = %s`
returns only one user's rows would prove nothing — it passes with no security at
all. So the isolation tests query *without* a WHERE clause, the way a buggy
query would, and assert the database returns nothing anyway. Covered: unfiltered
selects, lookup by known primary key, joins, `COUNT(*)`, cross-account insert
(refused by `WITH CHECK`), update and delete (0 rows), reassigning a row to
another user (refused), and the control case that a student can still read their
own data.

**What broke, and how it was caught.**

1. *A leftover route stub.* The first draft of `blueprints/student.py` had a
   `register_page()` that raised `NotImplementedError` plus a duplicate PUT
   route — an artifact of restructuring the handler mid-write. Caught on reading
   the file back before running anything. Replaced with one POST handler.
2. *A 500 where a 404 belonged.* `page_image` passed `_page_owner()` straight
   into `student_cursor(user_id=…)`. For an unknown page that is `None`, which
   raises `StudentIsolationError` — correct refusal, wrong response code. Now
   returns 404.
3. *A test count that did not add up.* The suite grew by 61 passing tests where
   the 57 written here predicted 57. Chased it rather than assuming: an attempt
   to diff against a stashed tree gave a false all-clear, because `git stash`
   leaves untracked files in place and most of the new files were untracked.
   Re-run by moving the new test files aside: the production changes alone add
   exactly 4. `tests/unit/test_migrations.py` parametrises twice over
   `migrations/*.sql`, so the two new migrations were automatically picked up by
   the repo's own guards — numbered-snake-case naming, and every `CREATE` being
   `IF NOT EXISTS` — and both pass. Benign, and a small piece of evidence that
   the existing test suite is doing its job.
4. *Four flake8 E231s* in `blueprints/content_import.py`. Pre-existing, in a
   file untouched here, and an artifact of running flake8 under Python 3.13
   locally where CI runs 3.11: 3.12+ tokenises inside f-strings, so
   `info.get('version','')` inside an f-string is now visible to pycodestyle.
   Not introduced by this phase and not a CI failure. Left alone.

**Deliberately not built.** Extraction (Phase 2), so a PDF is stored and its
page count recorded via pypdf, but no text is read. The daily page limit and the
spend cap (D-007) wait on measured cost. Magic-link sign-in waits for Phase 5
(D-003).

**Next.** Phase 2: the job queue wiring, the provider interface with retry and
fallback, the extract step, and the "check the text" screen.

---

## 2026-11-23 — Phase 1 follow-up: a deployment trap found before it shipped

**Context.** Adam asked for the migrations to be run against the real database.
They could not be run from this session: the container holds no credential for
the AnalytIQ Supabase project, and its network policy allows no outbound hosts,
so there is no connection to make. Instead the time went into making sure the
migrations apply cleanly whenever they do run — which turned up a real bug.

**Found.** `017_student_rls.sql` granted `student_api` membership to
`current_user` only: whoever applied the migration. On Supabase that is often
not who the application connects as. Migrations are frequently applied from the
SQL editor (running as `postgres`) while the app connects through the Supavisor
pooler. If the runtime role is not a member, `SET LOCAL ROLE student_api` is
refused and **every student request fails**, with a Postgres error —
"permission denied to set role" — that says nothing about the cause. Student
routes down, professor routes fine, and nothing in the message pointing at the
grant.

Reproduced rather than assumed: created a login role that is not a member and
confirmed `SET ROLE student_api` is refused.

**Fixed, in two places.**

1. `017_student_rls.sql` now grants membership to each of: the role applying the
   migration, the role that owns the student tables, and `postgres` where it
   exists. All three are already more privileged than `student_api` — which
   holds nothing but DML on thirteen tables — so this grants no new capability
   to anyone.
2. `core/student_db.py` catches the refusal and raises `StudentRoleUnavailable`
   carrying the exact statement to run: `GRANT student_api TO <the role in
   DATABASE_URL>;`. A deployment problem should not arrive disguised as a
   database error.

Three tests added (`TestRoleMembership`), including one that connects as a
non-member and asserts the error is actionable rather than raw.

**Verified.** Both migrations are idempotent — applied twice, still exactly 13
policies, no duplicates, exit 0. A full chain from an empty database
(`python db_migrate.py`, the same entry point as Render's `preDeployCommand`)
applies all 18 migrations and exits 0, producing 13 tables, 13 policies, a role
that cannot bypass RLS, and an unfiltered query that returns only the caller's
row.

Suite: **1015 passed, 10 skipped, 0 failed.**

**Still to do, and only Adam can do it.** The migrations have not been applied to
the AnalytIQ Supabase project. Either deploy the branch, which runs them via the
pre-deploy step, or paste the two files into the SQL editor. If the latter, the
app's own `DATABASE_URL` role may need the GRANT above — the new error message
will say so if it does.

---

## 2026-11-23 — CI failure on PR #50, and what it exposed

**Broke.** The first CI run failed: `1006 passed, 11 skipped, 9 errors`. All nine
traced to one fixture added the same day.

```
ERROR test_student_isolation.py::TestRoleMembership::test_a_non_member_cannot_read_student_rows_anyway
  psycopg2.errors.DependentObjectsStillExist:
  role "inttest_outsider" cannot be dropped because some objects depend on it
  DETAIL: privileges for schema public
ERROR test_superadmin.py::test_tenant_api_access — InFailedSqlTransaction
ERROR test_tenant_admin.py::...            — InFailedSqlTransaction   (×7 more)
```

**Two faults, not one.** The visible failure was `DROP ROLE` refusing to drop a
role that still held a privilege. The `REVOKE USAGE ON SCHEMA public` before it
was not enough — and, reproduced locally, *is* enough on PostgreSQL 16 but not
on the PostgreSQL 14 that CI runs. Postgres 15 changed the default privileges on
the `public` schema, which is why this passed locally and failed in CI.

The damaging fault was the second one. Both new fixtures wrote to and committed
`db_conn` — the session-scoped connection shared by the whole integration tier,
which the `tx` fixture wraps in a savepoint per test. When the `DROP ROLE` threw,
that shared connection was left in an aborted transaction, and every later test
using it died with `InFailedSqlTransaction`. One bad teardown in one file took
out nine tests across three. `test_student_isolation.py` sorts before
`test_superadmin.py` and `test_tenant_admin.py`, which is exactly the blast
pattern in the log.

**Fixed.**

1. `_drop_role_if_exists()` runs `DROP OWNED BY` before `DROP ROLE`, which clears
   privileges regardless of Postgres version, and is guarded on existence so it
   is safe both before creating the role and after — an interrupted run can no
   longer leave a role behind that breaks the next one.
2. The fixtures no longer touch `db_conn`. `own_conn` (its own connection) does
   the reads and writes that must commit; `admin_conn` (autocommit, also its
   own) does role lifecycle. `db_conn` is still depended on, because that is
   what guarantees migrations have run, but nothing in this file writes through
   it any more.

**Verified by breaking it on purpose.** A passing suite proves nothing here —
the suite passed locally *before* the fix too. So the teardown was sabotaged to
fail the same way CI's did, and the integration tier re-run:

| | teardown failure | result |
|---|---|---|
| before the fix | `DROP ROLE` throws | **9 errors** across 3 files |
| after the fix | forced `SELECT 1/0` | **2 errors**, both in this file; 63 passed |

The blast radius is now the file that caused it. Suite back to **1015 passed,
10 skipped, 0 failed**.

**Worth keeping in mind.** CI runs PostgreSQL 14 and Python 3.11; this container
has PostgreSQL 16 and Python 3.13. Both differences have now produced a
discrepancy — this one, and the f-string E231s noted above. A green local run is
evidence, not proof; CI is the arbiter.

---

## 2026-11-23 — Phase 1 verified in production, and one defect it found

**Deployed.** The merge triggered the Render deploy; the pre-deploy step applied
both migrations at 22:38 UTC, about 90 seconds after the merge. Confirmed
against the live database: `schema_migrations` records 016 and 017, there are 13
student tables and 13 policies, `student_api` has `rolbypassrls = false`, and
`postgres` is a member of it — twice, in fact, because PostgreSQL 16+ grants a
new role back to its creator and migration 017 then granted it explicitly.
Harmless duplication of the same membership.

**The live check that mattered.** A real authenticated call to
`GET /api/v1/student/profile` on myanalytiq.com returned:

```json
{"id": "831a00ef-9358-428d-bd5f-5593f03b1499", "display_name": null,
 "school": null, "daily_goal": 20}
```

That single response exercises the whole Phase 1 stack in production:
`student_cursor` opened, `SET LOCAL ROLE student_api` succeeded — which settles
the open question about the Supavisor pooler role, it *is* a member —
`app.user_id` was set, and RLS permitted the caller to create and read their own
row. The profile is created lazily, so that row did not exist until the call.

**Defect found by it: `display_name` was null and always would have been.**
`get_profile()` seeded the name from `g.name`. Nothing has ever set `g.name` —
`require_auth` sets `g.user_id`, `g.user_role`, `g.user_email`, `g.tenant_id`,
and that is all. The JWT carries a `name` claim, but nothing exposed it. Because
the read was a `getattr(g, "name", None)`, it failed silently: no exception, no
failing test, just a null where a name belonged, on every profile ever created.

A `getattr` with a default is how a typo survives a test suite. 57 tests on this
module did not catch it, because they asserted on the response rather than on
what was written, and the response faithfully reported the null.

Fixed in both halves: `require_auth` now exposes the claim as `g.user_name` (and
the test-bypass branch honours an `X-Test-User-Name` header for symmetry), and
`get_profile()` reads that, coercing an empty string to NULL. Two regression
tests now assert on the *arguments passed to the INSERT*, not on the response —
one that a name is stored when present, one that its absence stores NULL rather
than an empty string.

Suite: **1017 passed, 10 skipped, 0 failed.**

Existing profiles keep their null `display_name`; students can set it through
`PUT /api/v1/student/profile`. Not worth a backfill for a field the student
owns anyway.

---

## 2026-11-24 — Phase 2: extraction

**Built.** Scanned pages become editable text with page numbers.

| File | What it is |
|---|---|
| `prompts/extract_page.v1.md`, `extract_pdf.v1.md` | versioned prompts on disk, so a change is a reviewable diff |
| `services/student/provider.py` | the provider interface: `extract_page`, `extract_pdf`, retry, fallback, circuit breaker |
| `services/student/extract.py` | the three paths and the text-layer decision |
| `services/student/usage.py` | daily page limit and monthly cap, both failing closed |
| `workers/student_tasks.py` | the extract job on its own `student_extract` queue |
| `blueprints/student.py` | `POST …/extract`, `GET …/status`, `PUT …/pages/<id>/text` |
| `templates/student/`, `static/css/student.css`, `static/js/student-*.js` | the first student screens |

**No new dependencies.** `pypdf` was already pinned, and handing a scanned PDF
straight to the model avoided adding PyMuPDF or poppler to rasterise pages.

**Tests: 1105 passed, 10 skipped, 0 failed.** 68 new. The cost decision is
stated as a test that asserts the provider is *not called* for a text-layer
PDF, which is the only way to express "this must stay free".

Fixtures worth noting: the text-layer PDF is hand-built with a correct xref and
`%%EOF`, because a truncated one is rejected by pypdf and would silently test
the scanned path instead — the exact distinction under test. The first attempt
did precisely that and was caught.

**What broke, and how it was caught.**

1. *A garbled character and an argument-order bug* in the first draft of
   `provider.py`: the signature was `(model, prompt, …)` but the call site
   passed `prompt` positionally and `model` by keyword, so every call would
   have raised `TypeError`. Caught by parsing the file before running it.
2. *Schema validation did not trigger the fallback.* A test expected
   `ProviderUnavailable` and got `ProviderBadResponse`. The test's expectation
   was wrong but its instinct was right: validation ran after
   `call_with_fallback` returned, so a primary model answering `{"pages": []}`
   doomed the job without the fallback ever being tried. Fixed in the code, not
   the test → D-017.
3. *A dead `escapeHtml` that tripped a security guard.*
   `tests/unit/test_escape_html_attribute_safety.py` pins that every copy of
   that helper escapes double quotes — it exists because of a real stored-XSS
   fix. The copy written here lacked the `&quot;` replace and was not even
   used. Removed, and the one interpolated `innerHTML` on that screen replaced
   with DOM construction, so the screen has no attribute-injection surface.
4. *The "Pages" heading was overlapped by the drop zone.* Found by screenshotting
   the page on an iPhone viewport rather than assuming it rendered. `.stu-drop`
   is a `<label>`, which is `display: inline` by default, so its dashed border
   wrapped around the heading instead of forming a box. One line.
5. *A bandit MEDIUM finding on the new request call.* B113 at low confidence
   could not resolve `timeout=timeout or config.GEMINI_TIMEOUT` — but it pointed
   at a genuine hole: if both operands were falsy the expression is `None`, and
   requests treats that as wait-forever. Resolved explicitly with a floor.
6. *Two tests pinned behaviour this phase deliberately changed* — the async
   default and the source-detail column list. Both updated with the reason
   recorded, not quietly flipped.

**Verified beyond the suite.** Both student screens were rendered in a real
browser at iPhone width: no horizontal overflow at 320px, and the last card's
Save button confirmed clickable above the fixed tab bar with
`elementFromPoint`, not merely assumed from the CSS. Migrations still build a
database from empty.

**Deliberately not built.** Camera capture and the PWA shell (Phase 5).
Generation (Phase 3) — the source goes `uploaded → extracting → ready`, and
Phase 3 will insert `generating` between the last two.

**Next.** Phase 3: chunking, generation, the source-quote validator, and the
source deck screen.

---

## 2026-11-24 — Phase 3: generation

**Built.** Extracted text becomes grounded flashcards and practice exercises.

| File | What it is |
|---|---|
| `prompts/generate_items.v1.md` | the generation prompt, shaped so cloze grounding holds by construction |
| `services/student/validate.py` | the grounding check — pure code, no AI |
| `services/student/chunk.py` | heading-aware chunking with page attribution |
| `services/student/generate.py` | chunk → model → validate → dedupe → store |
| `workers/student_tasks.py` | the generate job and scoped regeneration |
| `blueprints/student.py` | generate, deck, card edit/delete, exercise delete |
| `templates/student/deck.html`, `static/js/student-deck.js` | the deck screen |
| `migrations/018_student_generation.sql` | generation bookkeeping on `student_jobs` |

**Tests: 1182 passed, 10 skipped, 0 failed.** 71 new.

**The validator was written as a target, then attacked.** The Phase 3
acceptance criterion is "the validator rejects a planted fake card", so most of
`test_student_validate.py` is fabrications a model plausibly produces: an
invented sentence, a paraphrase of a real one, two sentences stitched together,
a quote too short to prove anything, a cloze blanking a span the quote does not
contain, a cloze blanking the whole sentence. All rejected. The four
legitimate shapes — exact quote, reflowed whitespace, smart punctuation,
decomposed accents — all accepted.

The case that shaped the design: the page says NPV **greater** than zero, the
model offers **less** than zero. 95% similar, opposite meaning, and accepted by
any fuzzy matcher. That is why words are never normalised (D-022).

**Cloze got easier, not harder.** Adam asked for both card types. Letting the
model write a cloze front gives three strings that can disagree; having it
return only the quote and the span to blank means the front is *built* from
validated text. Front plus back reconstruct the source sentence by
construction, so that class of invention cannot occur (D-021).

**What broke, and how it was caught.**

1. *The deck claimed "All traced to your pages" above a line saying two items
   were dropped.* The pill was hardcoded in the template. Caught by
   screenshotting the screen with a realistic payload rather than trusting the
   markup — the kind of thing that reads fine in a diff and is nonsense on a
   page. The pill is now rendered from the real counts, and both states were
   re-checked in a browser.
2. *A Phase 2 test asserted `generate_items` was still a stub.* It is the
   counterpart of the stub list being deliberately loud, and Phase 3 made it
   false. Updated with the reason, and paired with a test that it is now
   actually implemented.
3. *A template edit appeared to do nothing.* Flask caches templates, and the
   dev server had been started before the edit. Not a product bug, but it
   briefly looked like one.

**Verified beyond the suite.** The deck screen rendered at iPhone width with a
realistic payload: no horizontal overflow at 320px, every item showing its
source sentence and page number, the dropped-item report expanding to show what
was discarded and why. Migrations still build a database from empty.

**Deliberately not built.** Review scheduling and practice (Phase 4), solve
mode (4b), short-answer grading against the rubric (4c) — Phase 3 generates the
`rubric` field but nothing scores against it yet.

**Next.** Phase 4: FSRS scheduling, the review session, the practice session,
and code-scored MCQ and numeric grading.

---

## 2026-11-24 — Phase 4: review and practice

**Built.** The product now has a reason to open it tomorrow.

| File | What it is |
|---|---|
| `services/student/scheduling.py` | FSRS with an implemented SM-2 fallback |
| `services/student/grading.py` | MCQ and numeric, decided in code |
| `blueprints/student.py` | review queue, rate, practice, attempt, home |
| `templates/student/{home,review,practice}.html` + JS | the three screens |
| `templates/index.html` | a Study card — the way in (D-027) |
| `migrations/019_student_review_state.sql` | the FSRS state columns §7 was missing |
| `requirements.txt` | `fsrs>=6.3.3,<7.0.0`, first new dependency since Phase 1 |

**Tests: 1316 passed, 10 skipped, 0 failed.** 132 new. `pip-audit` clean with
the new dependency, bandit clean at MEDIUM+, migrations build from empty.

**The schema was missing two FSRS fields.** Migration 016 was written from the
spec's §7 table — stability, difficulty, reps, lapses, state — which omits
`step` and `last_review`. Without `step` a learning card restarts its ladder on
every review and never graduates; without `last_review` FSRS computes intervals
from the wrong elapsed time. Both added in 019. This is the sort of gap that
only appears when the algorithm is actually wired up rather than specified.

**What broke, and how it was caught.**

1. *Every hidden element in the student app was visible.* "Show answer" sat
   next to the rating buttons it was supposed to be replaced by. The cause is
   general and was silently affecting Phase 2 and 3 screens too: the UA
   stylesheet gives `[hidden]` `display: none`, but any author rule that sets
   `display` beats it — and `.stu-btn` is `inline-flex`, `.stu-pill` is
   `inline-block`. One `[hidden] { display: none !important }` in
   `student.css` fixes the lot. **Found by screenshotting the review session.**
   The JS was correct, the tests were correct, and the markup read correctly;
   only looking at the rendered page showed it.
2. *`interval_minutes(state, rating, now)` took a required `rating` it never
   used* — the function loops over all four ratings by definition. Caught by
   calling it.

**Verified beyond the suite.** The review session rendered at iPhone width: no
overflow at 320px, rating buttons showing real intervals from the scheduler
(`Again 1m / Hard 6m / Good 10m / Easy 6d`), and the reveal transition checked
in both states via `offsetParent` rather than assumed from the CSS.

**On the entry point.** Adam reported he could not see any of the new work on
the live site. He was right, and nothing was broken — the student app had never
been linked from anywhere. Every phase had deliberately left the shared
navigation alone to protect the frozen professor product, and the cumulative
effect was three phases reachable only by typing a URL. Fixed with one card in
the student grid (D-027).

**Deliberately not built.** Solve mode (Phase 4b), short-answer rubric grading
(4c, D-011) — attempts are recorded unscored so nothing is lost.

**Next.** Phase 4b: problem-mode scan with the frame, SymPy verification,
try-it-first, and similar problems.

---

## 2026-11-24 — Two domains, one deployment

**Built.** `myanalytiq.org` becomes an institutional page; `myanalytiq.com`
stays the product.

| File | What it is |
|---|---|
| `core/factory.py` | `register_marketing_host` — Host-header routing |
| `templates/marketing.html`, `static/css/marketing.css`, `static/js/marketing.js` | the page |
| `config.py`, `.env.example` | `MARKETING_HOST`, `APP_HOST` |

Rules: `/` serves the page, `/static/*` is served normally so the page has its
CSS, everything else redirects to the same path on the app host. Inactive
unless the Host header matches, so local development, the tests and Render's
own `*.onrender.com` hostname are untouched.

**Why redirect rather than serve both.** The JWT is in `localStorage`, which is
per-origin. A student signed in on `.org` is signed out the instant a link
moves them to `.com`, with nothing to explain it. One origin for the app.

**Tests: 1335 passed, 10 skipped, 0 failed.** 19 new, which care as much about
what is *not* served on `.org` as what is.

**What broke, and how it was caught.**

1. *The support email rendered dark-on-dark.* Inline links in the page
   inherited a global `a` colour written for light surfaces, so
   `support@myanalytiq.org` was legible only by selecting it. Found by
   rendering the page; the markup gave no hint.
2. *A 301 on a POST drops the body.* Not a bug that appeared — one caught
   while writing the test for it. A browser downgrades a 301'd POST to a GET,
   so a form aimed at `.org` would arrive stripped of its payload. Non-GET
   methods now get 308.

**A correction to something stated earlier in this session.** I described the
password-reset URL in `blueprints/auth.py` as hardcoded to `.com`. It is not:
it prefers `config.FRONTEND_URL` and only falls back to a literal when that is
unset *and* the host is `onrender.com`. The behaviour was already correct.

**Not done here, and cannot be.** GoDaddy forwards `.org` to `.com` today. The
forward must be replaced with DNS pointing at the Render service, and `.org`
added to the service's custom domains, before any of this is reachable. That
is in Adam's GoDaddy and Render accounts, not in this repository.

---

# 2026-11-24 — Phase 4b: solve mode

Photograph one problem, get a worked solution where every number was computed
by SymPy rather than written by the model.

| File | What it is |
|---|---|
| `migrations/020_student_solution_notes.sql` | `steps_total`, `steps_verified`, `unverified_reason`, two indexes |
| `services/student/solve.py` | screening, parsing, child-process evaluation, the verdict |
| `services/student/finance.py` | NPV, IRR, annuities, descriptive stats, regression, probability |
| `prompts/solve_problem.v1.md` | the prompt, whose main job is "never state a computed value" |
| `services/student/provider.py` | `solve_problem`, `normalise_solve` |
| `workers/student_tasks.py` | the `solve_problem` Celery task |
| `blueprints/student.py` | five routes under `/api/v1/student` |
| `templates/student/solve.html`, `static/js/student-solve.js`, `static/css/student.css` | the screen |

**The contract.** The model returns `{"explain": ..., "expression": ...}` and
has no field for a value. Code computes every number. A `result` the model
sends anyway is stripped in the provider, before anything else sees it
(D-029). Three outcomes, all shown: verified, verified-with-the-AI-corrected,
and unverified with the failing step named (D-030).

**Tests: 1473 passed, 12 skipped, 0 failed** (1,464 → 1,473 after the last
fix; 1335 before this phase). 138 new across five files. `black` clean under
the CI-pinned 23.12.1, `bandit --severity-level medium` zero, and zero bandit
findings at *any* severity in the two new modules.

**What broke, and how it was caught.**

1. *The whole page scrolled sideways on a phone.* Found by screenshotting, as
   in Phase 4 — the tests were green and said nothing. `.stu-steps` is a grid,
   and a grid item's default `min-width: auto` means min-content, which for
   `white-space: pre` is the entire expression. The item refused to shrink, so
   `overflow-x: auto` never engaged and the *page* widened instead. Measured
   400px of content in a 390px viewport. Fixed with `min-width: 0` plus
   wrapping rather than scrolling, which is the better phone interaction
   anyway. Then measured every other student screen to check it was not
   systemic: all seven at zero overflow.
2. *`0.0970102574032726 = 0.0970102574`.* The formatter appended a rounded
   decimal beside the exact form — right for `sqrt(2) = 1.414213562`, absurd
   for a value that was already a decimal, where it prints the same number
   twice and reads like an equation. Now rounded in place when the exact form
   is already plain. Also found by looking, not by testing.
3. *`solve()` results compared as strings.* The engine computed `[2, 3]`, the
   model wrote "x = 2 or x = 3", and the mismatch notice fired on a correct
   answer. A solution set is not a single number, so rule 1 of the comparison
   did not apply and it fell through to string folding. Added the rule for
   "has numbers but is not one".
4. *`9.7%` versus `0.097`.* Same comparison, a units convention rather than an
   arithmetic disagreement. Handled explicitly — a number followed by `%` also
   counts as itself over 100 — rather than by loosening the tolerance to a
   factor of 100. Separately, the tolerance went from 1e-6 to 1e-3, because a
   model writing "about 9.7%" against a computed 0.0970102574 would otherwise
   fire the correction notice on nearly every rate problem. Safe in this one
   place: the comparison decides whether to show a *note*, never which number
   to show.
5. *`black` locally is 26.5.1; CI pins 23.12.1.* The `black` on PATH is not
   the installed package — `python -m black` is, which is also what CI runs.
   The first formatting pass used the wrong one and introduced changes 23.12.1
   disagrees with. This is the third time a local-versus-CI version gap has
   caused a real discrepancy in this project (3.13 vs 3.11, PG16 vs PG14, now
   black). Checked with the pinned version afterwards: clean.
6. *Bandit B110 on a bare `except: pass`.* In the child's `finally`, closing
   the pipe. Swallowing is correct there — nothing may stop the child reaching
   `os._exit` — but the bare form said nothing about why. Replaced with
   `contextlib.suppress(OSError)` and a comment.

**Verified rather than assumed.** The hard timeout was tested against a
genuinely pathological integral at a 3s budget: the deadline held at 3.0s and
step 1's result survived. The injection suite runs sixteen attacks, including
the no-imports-needed `__class__.__bases__` walk, and one test deliberately
bypasses the screener to prove the empty-`global_dict` layer holds on its own.
Integration tests ran against a real Postgres from an empty database, so
migration 020 is proven to apply, and the RLS tests select the new columns
with no WHERE clause and still get nothing back.

**Known limits, stated rather than hidden.** The answer comparison is shallow
by design: it parses numbers out of the model's prose, not mathematics. A
model that writes a computed value into its `explain` text is asked not to by
the prompt, and nothing in code can stop it — that prose is displayed as
prose, with "Nothing to compute in this step" beneath it. Local Postgres is 16
and CI is 14, so CI remains the authority on the migration.

**Not in this phase.** Short-answer rubric grading (D-011), an interactive
"try it yourself", and checking a student's own handwritten working. Those are
Phase 4c.

---

# 2026-11-24 — Phase 4c: short-answer grading

The D-011 commitment. MCQ and numeric have been graded in code since Phase 4;
short answers saved with *"Saved. Short answers are marked once that is
switched on."* — a string students could read on the live site.

| File | What it is |
|---|---|
| `migrations/021_student_rubric_grading.sql` | `rubric_points`, `criteria`, `graded_at`, `answers_graded`, a partial index |
| `services/student/rubric.py` | the grounding check and the score, no AI in it |
| `prompts/grade_short.v1.md` | the prompt, whose main job is "quote the student, not the rubric" |
| `prompts/generate_items.v2.md` | emits `rubric_points`; v1 stays for everything already generated |
| `services/student/provider.py` | `grade_answer`, `normalise_claims` — the last explicit stub is gone |
| `services/student/grading.py`, `validate.py` | the `short` path, both rubric shapes accepted |
| `services/student/usage.py`, `config.py` | the separate daily marking cap |
| `blueprints/student.py` | marking on submit, `POST /attempts/<id>/mark`, `GET /attempts/unmarked` |
| `static/js/student-practice.js`, `templates/`, `static/css/student.css` | per-point feedback |

**The contract.** The marker is asked *which words of the student's answer meet
this point*, never for a score. `rubric.py` verifies each quote against the
answer with `validate.normalise` — the same function Phase 3 uses — and counts
the verified ones. A point claimed without quotable evidence does not count
(D-033). Marking has its own daily cap, and hitting it leaves the answer saved
and unmarked rather than scored zero (D-034).

**Tests: 1542 passed, 12 skipped, 0 failed** (1473 before this phase). 69 new.
`black` clean under the CI-pinned 23.12.1, `bandit --severity-level medium`
zero, zero bandit findings at any severity in `services/student/`.

**Verified rather than assumed.** The grounding check was deliberately
sabotaged — `grounded = claimed`, trusting the model — and the suite went from
31 passed to **4 failed**, including the sycophancy test. The file's claim that
it would catch a removed check is therefore true rather than hopeful.

**What broke, and how it was caught.**

1. *A 2-of-3 answer was marked in red.* Found by screenshotting. `correct` is
   False for anything short of full marks, and the pill picked its colour from
   `correct` alone — so an answer that earned two thirds got the same red as a
   wrong multiple choice. It now colours by score: green at full, amber for
   partial, red at zero. The tests were green throughout; they assert the
   score, and the score was right.
2. *The answer box was one line.* A `<input type="text">` for a question
   asking for "a sentence or two" — tolerable while short answers went
   unmarked, wrong once each sentence is marked point by point, because the
   student could not read back what they had written. Now a textarea.
3. *The verdict pill held a whole sentence.* "2 of 3 points covered. Missing:
   Concludes the project is accepted when NPV is positive" wrapped across
   three lines inside a pill built for short labels. The criteria list below
   already names the missing point more readably, so the pill is now just
   "2 of 3 points".
4. *Four Phase 4 tests broke, and one of them should have.* Three were
   mechanical — the attempt query gained two columns, so the mock rows needed
   two more. The fourth, `test_a_short_answer_is_saved_unscored`, asserted the
   behaviour this phase deliberately replaces. It was rewritten rather than
   deleted: what it was really protecting is that a student's words are never
   lost, which still holds and is still pinned.

**A limit worth naming.** The grounding check biases towards under-marking: a
point the student genuinely made, in words the marker paraphrases rather than
copies, scores as missed. `ungrounded_claims` is recorded on every attempt so
that this is a number we can watch rather than a quiet drop in marks. The UI
distinguishes it too — "we could not find where you said this" is a different
sentence from "you missed this", and only one of them is something we know.

**Not in this phase.** Checking a student's own handwritten working — a photo
of their working, aligned against a solution, with the step where they went
wrong identified. That was listed as Phase 4c when Phase 4b was scoped; on
reflection it is its own phase, not a sibling of short-answer marking, and
saying so beat folding it in quietly.

---

# 2026-11-24 — Gap audit, and the three things it turned up

Adam asked for a read of the whole repository before moving on. The findings
are in `docs/GAPS.md` (16 entries, four severities). This entry is what was
*fixed* in the same pass.

**G-0 — solve mode could not work against a real database.** The worst of
them, and not on the list until the fix work surfaced it. Phase 4b's
`start_solve` writes `status = 'solving'`; migration 016's CHECK constraint
never allowed that value. Against Postgres the UPDATE raises
`check_violation`, the transaction aborts, and the endpoint 500s. The whole of
Phase 4b was non-functional in production and CI was green.

The reason nothing caught it is the part worth keeping: **every route test
mocks the cursor, and a MagicMock accepts any SQL at all.** 1,542 tests said
nothing about whether the statement was valid. Fixed by migration 022, plus
`SOURCE_STATUSES` as one declared list the application writes from, enforced
at the call site, and an integration test that compares it against the live
constraint in both directions (D-036). Reverting the constraint to its 016
form fails 3 of those 9 tests, so the guard is real.

**G-1 — the Decks tab served the professor platform.** `/student/sources` has
been in the tab bar of every student screen since Phase 2 with no template
behind it, so the generic frontend route fell through to `index.html`. A
quarter of the navigation, everywhere, left the mobile app — with a 200 and
nothing in any log.

Built `templates/student/sources.html` and `static/js/student-sources.js`:
every scan with its status in words, what came out of it, and a destination
that depends on where the scan actually is. That last part fixed a second
thing — the home screen sent every source to `/student/deck` regardless of
status, so a scan still being read opened an empty deck. Both screens now
route a scan in flight to the progress screen and a problem to its solution.

`GET /sources` gained card, exercise and solution counts, as correlated
subqueries so a source with nothing generated still appears with a zero —
which is the case a student most needs to see.

`tests/unit/test_student_navigation.py` reads the tab bar out of `_base.html`
and asserts every link returns the student shell, so a hand-written tab and a
path-discovered template cannot drift apart again. Removing `sources.html`
fails 2 of its 10 tests.

**G-2 — nothing could reach the marking backfill.** Phase 4c built
`POST /attempts/<id>/mark` and `GET /attempts/unmarked` so an answer left
unmarked by the daily cap or a model outage is recoverable, then shipped with
no caller. Now a "Waiting to be marked" section on the home screen, one
button per answer — per answer rather than "mark all", for the same reason the
endpoint is: one tap should not spend a day's allowance. A failure there never
blocks the home screen.

**Also fixed, found by screenshotting.** `.stu-btn` never reset
`text-decoration`, so every `<a class="stu-btn">` rendered as underlined link
text. Systemic since Phase 4: "Back home" on the review and practice screens
has looked like that all along. One declaration fixed all four, verified by
reading computed style on each screen.

**Tests: 1563 passed, 12 skipped, 0 failed** (1542 before). flake8, black
(pinned 23.12.1) and bandit all clean.

**Still open from the audit**, in rough priority: the `solve_problem` Celery
task is not routed to the student queue (G-3), `student_ai_logs` is a dead
table (G-4), `POST /exercises/<id>/attempt` spends money with no rate limit
(G-5), `RUN_MIGRATIONS_ON_BOOT` is still on alongside the deploy step (G-6),
the student schema is absent from `DATABASE_SCHEMA.md` (G-7), and
`workers/student_tasks.py` is the least-covered module in the stack at 59%
(G-11).

---

# 2026-11-24 — Audit backlog (A), before Phase 5

Six of the sixteen gap-audit findings closed. Ordered by risk, not by effort.

**The worker is tested against a real database now (G-11, D-037).** The point
is not the coverage number, though it went 59% → 78%. It is that
`tests/unit/test_student_worker.py` mocks `student_cursor`, and a `MagicMock`
accepts any SQL you hand it — which is exactly how Phase 4b's `'solving'`
status reached production. The new
`tests/integration/test_student_worker_jobs.py` runs all three job bodies
against real Postgres with only storage and the provider mocked, and asserts
on rows read back.

Proven, not claimed: rename a column to `rubric_pointz` in the exercise
INSERT and the new tests fail while **all 21 old unit tests pass**. Write an
invalid status and seven new tests fail.

**`solve_problem` now goes to the student queue (G-3).** It was never added to
`task_routes`, so it fell to the default `celery` queue — it ran, but behind
professor work, which is the one thing the separate queue exists to prevent.
`tests/unit/test_celery_queue_routing.py` reads the worker's actual `-Q` out
of `render.yaml` and checks it against the declared routes, so configuration
and code cannot drift apart again. It catches both of this project's historical
versions of this bug: removing the route fails 2 tests, removing `-Q`
altogether fails 3.

**`student_ai_logs` is no longer a dead table (G-4).** Written now from all
three jobs. Deliberately without token counts: `student_jobs` already totals
those per job, and two sources for one number would disagree. What it adds is
the thing job-level columns cannot have — `student_jobs.provider`/`model`
record only the model that *finished*, so a job that fell back leaves no trace
that the primary failed, which is precisely the failure the fallback chain
exists for. `_log_ai_call` never raises; a missing log line must not fail a
scan that already succeeded.

**`POST /exercises/<id>/attempt` is rate-limited (G-5)**, at 120/hour. It has
spent money per request since Phase 4c and was the only AI-spending student
route without one.

**`RUN_MIGRATIONS_ON_BOOT=false` in render.yaml (G-6).** `preDeployCommand`
already runs `db_migrate.py`, which exits non-zero and blocks a deploy; the
boot-time runner only logs a warning. One gate is enough and it should be the
one that can fail loudly. The comment above `preDeployCommand` has asked for
this change since it was written.

**The student schema is documented (G-7).** All 13 tables, in
`DATABASE_SCHEMA.md`. The generator already errored on an undescribed table —
nobody had run it since migration 016 — so the fix was to add them to
`scripts/dump_schema_doc.py` and regenerate. 33 documented tables + 13 student
= 46, which matches the database exactly.

**Tests: 1584 passed, 12 skipped, 0 failed** (1563 before). flake8, black
(pinned 23.12.1) and bandit all clean.

**Still open from the audit:** no e2e test touches the mobile app (G-12), the
`student-` JavaScript prefix covers two different products (G-13), 36
env-backed settings are undocumented in `.env.example` (G-9), the README does
not mention the student app (G-10), `docs/AUDIT.md` still reads as a Phase 0
snapshot (G-8), and the two product questions for Adam: a student still lands
on the professor platform after login (G-14), and courses and profile have
APIs with no UI (G-15).

**CI caught the fifth one, and this time it is guarded.** The queue-routing
test did `import yaml` to read render.yaml. PyYAML is not declared in either
requirements file — it is installed on this machine only because **bandit**
depends on it, and CI installs bandit in a *different job* from the tests. So
the import passed locally and aborted collection in CI: not one test failing,
the whole suite refusing to run.

Fixed by removing the dependency rather than adding one — the test needs one
line out of render.yaml, which a regex gets without a YAML parser, and it
still catches both historical queue bugs.

The useful part is `tests/unit/test_declared_dependencies.py`. Five
local-versus-CI discrepancies have now cost real time in this project —
Python 3.13 vs 3.11, PostgreSQL 16 vs 14, `black` on PATH vs `python -m
black`, a gate I did not run, and now an undeclared import. What they share
is that the development machine is more generous than CI, so "it works here"
proves nothing. This one is checkable in code: walk every import in the
repository, resolve it to a distribution, and fail if nothing declares it.
Reintroducing `import yaml` fails it by name and file.

It carries its own guard too. A checker that quietly stopped finding anything
would pass for ever while checking nothing, so a second test asserts that
yaml is still importable here and still undeclared — the exact condition that
broke the build.

`jinja2` and `werkzeug` are allowed explicitly: application code imports both
directly and Flask supplies them, which is a real undeclared dependency but a
benign one. Listing them beats a silent exception.

---

# 2026-11-24 — Phase 5: the installable app

Manifest, service worker, offline review, magic-link sign-in, a settings
screen, and students finally landing in their own app.

| File | What it is |
|---|---|
| `static/manifest.json`, `static/icons/*` | installable metadata; `start_url` is `/student/home` |
| `scripts/generate_pwa_icons.js` | generates the five icons from the brand colours |
| `static/sw.js`, `core/factory.py` | the service worker, served from `/` so its scope covers the app |
| `static/js/student-pwa.js` | registration, the update banner, the install prompt, the kill switch |
| `migrations/023_magic_link_tokens.sql` | single-use sign-in links, hashed at rest |
| `blueprints/auth.py` | `_issue_session` extracted; magic-link request/consume; `signin-methods` |
| `templates/signin-link.html`, `static/js/signin-link.js` | the exchange page |
| `static/js/magic-link.js`, `templates/login.html` | "email me a sign-in link" |
| `static/js/auth.js` | `homeForCurrentUser()` — students go to the student app |
| `templates/student/settings.html`, `static/js/student-settings.js` | profile, courses, install, reset, sign out |
| `static/js/student-review.js`, `student-scan.js` | offline review; scanning says it needs a network |
| `config.py`, `.env.example` | FEATURE_EMAIL fixed, `MAGIC_LINK_EXPIRY_MINUTES` |

**Tests: 1623 passed, 12 skipped, 0 failed** (1587 before). flake8, black
(pinned 23.12.1) and bandit all clean.

**Verified in a real browser, not just by reading the source.** Playwright
registered the worker and reported back: scope `/` rather than `/static/`,
24 shell entries cached, **zero API paths among them**, manifest linked. The
magic-link flow was run end to end against Postgres: the token emailed, the
same token refused the second time, the stored value a 64-character hash
rather than the token itself, and an unknown address getting a byte-identical
response to a known one.

**What broke, and how it was caught.**

1. *The service worker would have been cached for 24 hours.* Found by writing
   the test for it. `/sw.js` is a `.js` file, so the static-asset hook in
   `core/factory.py` overrode the route's `no-store` with
   `public, max-age=86400`. A worker that cannot be replaced for a day turns
   one bad deploy into a permanent one for everyone who already loaded it —
   the precise failure the header exists to prevent. The route had the right
   header; something else was taking it away.
2. *`FEATURE_EMAIL` asked for credentials that do nothing.* `config.validate()`
   required `MAIL_USERNAME` and `MAIL_PASSWORD`. Nothing in the application
   opens an SMTP connection — there is no `smtplib` anywhere — and the
   credential that actually sends, `RESEND_API_KEY`, was never checked. So
   turning the flag on, which is what Adam asked for, would have demanded two
   unused secrets and then failed at the first send for want of a third.
3. *Settings reused the page editor for one-line fields.* `.stu-page__text`
   is the extracted-text editor: monospace, 160px tall, sized for a paragraph
   of OCR. On a course name it rendered as a big empty textarea. Found by
   screenshotting; fixed with a real `.stu-input`.
4. *`window.authManager` is always undefined.* `auth.js` declares it with
   `const` at the top level of a classic script, which makes a script-scope
   binding and not a property of `window`. My first draft checked
   `window.authManager` and would have silently taken the fallback path every
   time. Referenced by bare name with a `typeof` guard instead.
5. *Two ports wasted on Chromium's blocklist.* 5060 and 5061 are SIP ports and
   it refuses to navigate to them — `ERR_UNSAFE_PORT`, which reads like a
   server problem and is not.
6. *A stale template told me the CSS fix had failed.* Flask caches compiled
   templates and the server predated the edit, so the page still carried the
   old class and the screenshot looked worse than before. Measuring the
   computed style rather than trusting the picture is what showed the class
   attribute itself was stale.

**Not done, and it is in Adam's hands.** `FEATURE_EMAIL=True` is now in
`.env.example` with `adamelharouchi@myanalytiq.org` as the sender, but the
magic-link button stays hidden until the deployment has a `RESEND_API_KEY`
and that address is verified in Resend. `/api/v1/auth/signin-methods` is what
the login page asks, so the button appears on its own once both are true —
no deploy needed to switch it on.

---

# 2026-11-24 — Phase 6: instrumentation

The numbers behind the product, for the person running it.

| File | What it is |
|---|---|
| `services/student/analytics.py` | the read layer — aggregates only, reads as the owner |
| `blueprints/student_analytics.py` | three superadmin endpoints |
| `templates/admin-student-analytics.html`, `static/js/admin-student-analytics.js`, `static/css/admin-analytics.css` | the dashboard |
| `blueprints/health.py` | `/api/health/detail` now reports pending migrations (G-6) |
| `config.py`, `.env.example` | token prices |

**Most of the data already existed.** Every phase has been writing it —
tokens per job since Phase 2, reject counts since Phase 3, verified and
mismatch flags since 4b, `claimed_without_evidence` since 4c, per-call model
since the audit backlog. Phase 6 is mostly *reading*, which made it a smaller
phase than it sounded.

**The decision it unblocks.** `cost_per_page_usd` is the figure D-007
deferred the daily page limit on. The limit has been a placeholder 30 since
Phase 2 with a note saying to set it from a measured number. That number now
has somewhere to come from — it needs real traffic and a configured price,
not a guess.

**The design risk, and what bounds it.** This is the one module that reads
across accounts, because RLS would otherwise scope every "platform total" to
whoever is signed in. `tests/integration/test_analytics_privacy.py` seeds a
student whose every text field carries a unique marker and fails if it
appears in any response — plus a stronger test that rejects *any* unexpected
string, so a leak need not contain the marker to be caught. Demonstrated by
adding a plausible "recent errors" field that selects `student_ai_logs.error`:
four tests fail (D-042).

**Tests: 1658 passed, 12 skipped, 0 failed** (1623 before). The cost
arithmetic is checked against hand-worked numbers — 1M tokens in at $0.10/M
plus 500k out at $0.40/M over 10 pages is $0.03 a page — so the test is a
check on the code rather than a copy of it. flake8, black and bandit clean.

**What broke, and how it was caught.**

1. *The "Again" hint asserted a verdict.* "Too high: cards are too hard" sat
   under 18.2%, which is fine. The hint was meant to explain what a high
   value means and instead claimed the current one was high. Found by reading
   the screenshot rather than the code.
2. *A dollar total with four decimal places.* `$3.4800` reads as a rate, not
   a sum. Per-unit costs need the places; totals do not.
3. *A bare `app.test_client()` is not the pytest `client`.* The
   `X-Test-User-ID` headers only authenticate under the fixture, so my first
   check of the migration health field was reading a 401 and showing `null`.
   Two minutes spent suspecting the code before checking the status code.

**Also closed:** G-6, the last of the audit's severity-3 items — nothing
reported migration drift, so a schema that never applied looked exactly like
one that did. `/api/health` is unchanged and still returns only `{"status"}`:
it is Render's unauthenticated probe and must not start listing internals.

**A note on reading it today.** You have no users, so most of this will say
"No data yet". That is deliberate — see D-043 — and it is the honest state
rather than a wall of zeros.

---

# 2026-11-24 — Driving the app end to end, on a simulated iPhone

Adam asked for the app to be run and played with rather than tested. So:
a real signup, a real sign-in through the form, and the whole journey —
scan, extract, generate, deck, review, rate, practice — against a real
Postgres with migrations applied from empty. The only things faked were the
two services this box has no credentials for: Supabase storage and Gemini.

**18 of 20 steps passed.** Sign-in put a student on `/student/home` (D-038),
all four tabs served the student shell, the scan uploaded and extracted, the
deck came out with 2 cards and 3 exercises, the Decks tab listed it with
counts, the review queue filled, the card revealed and rated, and practice
showed a question. The card planted with a fabricated `source_quote` was
rejected by the Phase 3 grounding check without being asked to.

The two failures were the harness reading job status before the inline
worker had finished, not product faults — the deck was correct a moment
later.

**Three real findings, all now fixed.**

1. *The install card was invisible on every iPhone.* `beforeinstallprompt`
   is a Chromium API; Safari has never implemented it. Treating "no prompt
   fired" as "cannot install" meant the one platform that is most of the
   audience for a student phone app got no install guidance at all. iOS now
   gets Share → Add to Home Screen, and iPadOS 13+ is detected by touch
   points because it reports a desktop Safari user agent.
2. *`/api/health/detail` reported a connection pool of 25/2 when the real
   one is 5/1.* Hardcoded since before this project. It is the number
   somebody would look at while debugging "connection pool exhausted", and
   it was five times too reassuring. Now read from config.
3. *`DB_POOL_MAX` defaults to 5.* Not a leak — measured: twelve requests
   against four endpoints left the connection count flat at 4. But the app's
   pages fire requests in parallel (settings loads profile and courses at
   once; home loads home and unmarked answers), and five is thin for a
   cohort. One environment variable, worth raising before a pilot.

**On Xcode.** Adam asked to add it so the app could be tried on an iPhone.
There is nothing for it to open: no `.xcodeproj`, no Swift, no iOS target —
this is a PWA, and the way onto a phone is Safari → Share → Add to Home
Screen, which works today. An App Store listing would mean wrapping the
existing web app with Capacitor, which can be scaffolded here but can only
be built and signed on a Mac with an Apple Developer account. Recorded
because the question will come back.

**Tests: 1659 passed, 12 skipped, 0 failed.**

---

## 2026-11-24 — The install that was not an install

Adam added the app to his iPhone home screen from `myanalytiq.com` and
reported the URLs were confusing: `myanalytiq.com` vs `myanalytiq.com/home`.
Both halves of that turned out to be real.

**What was broken.** `templates/student/_base.html` was the only template in
the repository linking `rel="manifest"`. `landing.html` — served at
`myanalytiq.com` — had zero manifest references and no link into the student
app at all; its only way in is `/login`. Adding that page to a home screen
gave iOS no manifest, so no `start_url`, no standalone display, and an icon
that reopened the marketing page in Safari.

**What was fixed.** The manifest and the iOS home-screen tags now ship on
`/` and `/login` as well as `/student/*`. The installed icon opens
`/student/home` wherever it was added from. `/home` is deliberately left
out — see D-044.

**What was not fixed.** `homeForCurrentUser()` still routes any non-student
account to `/home`, so signing in with Adam's own account on a phone lands
on the professor platform rather than the app. That is D-038 working as
decided, and changing it is a product call.

**Tests.** Three added to `tests/unit/test_pwa_shell.py`: the public entry
pages link the manifest (parametrized over `/` and `/login`), and the
professor platform does not. Both of the first two fail with the fix
reverted and pass with it; the third guards the exclusion.

One local-vs-CI gap worth noting: `TestHealthReportsTheRealPool` needs a
real database and lives in `tests/unit/`. CI supplies one via
`TEST_DATABASE_URL`, so it is green there, but it fails on a fresh
container until local Postgres has a usable role.

**Tests: 1667 passed, 12 skipped, 0 failed.**

---

## 2026-11-24 — One product, one address

Adam set the URL structure he wanted, then changed it mid-decision: the
marketing page he had planned to move to `/home` should just be deleted,
"because of the switch in goal and product/service."

**Before:** `/` marketing · `/home` professor platform · `/student/home`
the app.
**After:** `/` the app · `/home` → `/professor` · `/professor` the
platform · `/student/home` → `/`.

**Smaller than it looked.** Only three references to `/home` existed in
the whole repository, all in JavaScript, none in a template. And
`/professor` already resolved — the catch-all falls through to
`index.html` when no template matches the path. It is now a declared
route, because that fallback changed to the student app and the platform
would otherwise have lost its only address.

**What `templates/landing.html` was hiding.** Deleting it broke two CSP
tests that had been asserting the nonce plumbing against `/` — the
landing page was the page they used because it had an inline script. The
student shell loads only external scripts. Repointed at `/professor`,
which inherits `templates/base.html` and still has one, so the property
under test is unchanged.

**A sixth local-vs-CI gap, running the other way.** flake8 reported four
E231s in `blueprints/content_import.py`, a file this change never
touched. They are real on Python 3.12+ and invisible on 3.11: PEP 701
made f-strings tokenizable, so the linter can now see the missing space
after a comma *inside* `f"{d.get('a','')}"`. Local is 3.13, CI is 3.11,
so CI is green on code that fails here. Reproduced with a two-line file
to be sure it was the Python version and not the config.

Left alone — unrelated to this change, and pre-existing on `main` — but
it will turn CI red the day the runner moves to 3.12. Recorded in
`CLAUDE.md` so the next session recognises it instead of "fixing"
unrelated files.

**Tests.** `tests/unit/test_url_structure.py`, ten of them: each URL
serves the right product, both redirects are permanent and land on the
right page, `/professor` is a declared rule rather than a fallthrough,
and a typo keeps you in the student app. Five fail with the routing
reverted. Also a new test that the manifest's `id` did *not* move with
its `start_url`, since moving it would offer a duplicate install rather
than an update.

**Tests: 1678 passed, 12 skipped, 0 failed.**

---

## 2026-11-24 — Letting the person pick

D-045 gave each product an address. This closes the question it left
open: which one a signed-in account goes to. Adam asked to be able to
choose, which is the right answer — role cannot tell you whether a
professor on a phone wants to mark coursework or study from their own
notes.

A dual-access account now gets `/choose` once per device; a student is
never asked. Switching back is a card in student settings and a **Study**
link in the platform nav, and both record the choice rather than just
navigating.

**The interesting problem was where to put four small functions.**
`auth.js` is the obvious home and is wrong: 18 templates load it, and the
student app is not among them, so the settings switch would have thrown
`ReferenceError` the first time anyone pressed it. Duplicating the
localStorage key into the student app would have let the two drift.

`static/js/constants.js` turned out to be the only file both shells
load — `base.html`, `student/_base.html`, and `signin-link.html`
standalone. Functions in a file called constants is a small wart; a key
defined twice is a bigger one. Tested directly: six tests fail if the
helpers move back out, and one asserts `auth.js` does not redefine them.

**A test that failed on its own documentation.** The CSP check asserted
`"onclick" not in body`. The page has no inline handler — but it has a
comment *explaining* that it has no inline handler, and `base.html` has
two more in JavaScript comments. Now matches an actual attribute.

Also folded in: the magic-link sign-in had its own copy of the role check
and now calls `homeForCurrentUser()` like the password form. Two copies
of a routing rule is two rules.

**Tests.** `tests/unit/test_surface_choice.py`, 26 of them. Checked
against two deliberate regressions: moving the helpers out of
`constants.js` fails six, and making the settings switch navigate without
recording fails the one that names it.

**Tests: 1704 passed, 12 skipped, 0 failed.**

---

## 2026-11-25 — A domain nobody owns

Adam mentioned in passing that the `myanalytiq.org` registration expires
next month and he will not renew it. Two defaults in this codebase
granted platform access by naming that domain.

`detect_role_from_email()` returned `superadmin` for any
`@myanalytiq.org` address, and it is reached on signup.
`config.PLATFORM_OWNER_EMAIL` defaulted to `aelharouchi@myanalytiq.org`
and carries unrestricted superadmin — past the guards that stop one
superadmin impersonating or deleting another. Once the registration
lapses, anyone can buy the domain, create the mailbox and walk in: via a
new signup, or via a password reset or magic link for a `.org` account
that already exists and is already approved.

Both now say `.com`.

**The part worth recording** is that the first answer was "superadmin is
fine, I won't be needing it because of the pivot." True of Adam and
irrelevant to the attacker — the grant stays in the code whether or not
he uses it, and superadmin is not confined to the product being retired:
`blueprints/superadmin.py:380` impersonates any user, students included,
and the Phase 6 analytics layer reads past RLS by design. Saying that
once, with the line numbers, changed the answer to "delete it".

**Tested as a property.** Rather than pinning the two instances,
`test_no_default_grants_anything_to_a_domain_we_do_not_own` walks the
access-deciding defaults in `config.py` and fails on any mention of
`myanalytiq.org`, so the next one is caught too. Restoring either
original value fails the suite — checked both ways round. The suffix
boundary is pinned as well, since `endswith` is what makes
`a@myanalytiq.com.evil.test` safe.

**An environment note, not a code one.** Three tests failed mid-session
with 155 skips instead of the usual 12. Local Postgres had stopped, not
a regression — `service postgresql start` and the documented `ALTER
ROLE` brought it back and the suite was green. Worth knowing that the
skip count is the tell: 12 is normal, 155 means no database.

**Tests: 1706 passed, 12 skipped, 0 failed.**

---

## 2026-11-25 — N1: the API, ready for a phone

The first step of `docs/NATIVE_APP_PLAN.md`. Server-side only, with no
native code. When the Expo app starts in N2, everything it needs
already exists and has tests.

| File | What it is |
|---|---|
| `blueprints/users.py` | account deletion removes files too; password *or* a recent sign-in; 403 for a wrong password |
| `core/auth.py`, `blueprints/auth.py` | `auth_time`, set by a real sign-in only |
| `core/storage.py` | `delete_student_files` pages through the bucket |
| `templates/student/settings.html`, `static/js/student-settings.js` | a Delete account card |
| `blueprints/mobile.py` | `/api/v1/app/config`, the 426 version gate, the two `/.well-known` files |
| `core/extensions.py` | rate limits keyed per account, or per IP+email when signing in |
| `migrations/024_student_devices.sql`, `blueprints/student.py` | where push notifications will go |
| `scripts/dump_schema_doc.py`, `docs/DATABASE_SCHEMA.md` | `student_devices`, and `magic_link_tokens`, which had been missing since migration 023 |

Decisions D-048 to D-054.

**Run the way CI runs, for the first time on this machine.** This Mac has
Python 3.9 and no Postgres. Rather than adding another local-versus-CI
gap to the five already recorded, the suite ran in a `python:3.11-slim`
container with the pinned requirements, against a `postgres:14-alpine`
container started empty. That is CI's Python and CI's Postgres, so the
migrations were proved from nothing on the version that matters.

**Every fix was broken on purpose to prove its test.** CLAUDE.md asks
for this; here is each one:

| Reverted to the old behaviour | Tests that fail |
|---|---|
| never call `delete_student_files` | 4 |
| one `bucket.list` call, no paging | 2 |
| `/refresh` stamps `auth_time` too | 1 |
| ignore a typed password inside the window | 1 |
| a gate that requires an `Origin` header | 4 of the 5 contract tests |
| the `/.well-known` routes removed | 4, and the path serves `200 text/html` |
| rate limits keyed per IP again | 3 |
| skip `student_claim_push_token` | 1 |

**What broke, and how it was caught.**

1. *A wrong password deleted the account.* Found by using the screen in
   a real browser, after every test was green. The first version
   skipped the password check entirely for a sign-in under ten minutes
   old, so a typed, wrong password was ignored. A typed password is now
   always checked; the window only stands in for a blank one (D-049).
   The test for it fails against the first version.
2. *A wrong password signed the student out.* The endpoint answered
   401, which every client reads as an expired session. `authFetch`
   refreshed, retried, got 401 again and threw the student out. The
   professor profile page has had this since the endpoint was written.
   It is 403 now.
3. *Deleting an account left every uploaded file behind.* The function
   that removes them existed from Phase 1 and was never called (D-050).
4. *That function would have stopped at 100 scans.* Supabase's listing
   returns one page and gives no sign there is more.
5. *iOS would have been handed HTML.* With no route,
   `/.well-known/apple-app-site-association` fell through to the
   catch-all and returned the student app with a 200 (D-053).
6. *The schema-doc generator refused to run.* `magic_link_tokens`
   (migration 023) was never added to it, so `DATABASE_SCHEMA.md` has
   been a migration behind since Phase 5.
7. *`.env.example` still suggested `owner@myanalytiq.org` as the
   platform owner.* Copying it would have recreated exactly the hole
   D-047 closed. It is `.com` now.

**Found, and left for Adam.** Production's default rate limit is 50
requests an hour on every route without its own limit. That is measured,
not read off the config: the 51st request in an hour returns 429. Solve
polls every 1.5 s, so one student solving one problem goes over it.
Keying per account (D-052) stops a classroom sharing one allowance. It
does not make one student's allowance big enough, and the number is a
product call.

**Not done, deliberately.** `MAIL_DEFAULT_SENDER` still defaults to the
`.org` address. Switching the default before a `.com` sender is verified
in Resend would break magic links today rather than in December.

**Verified in a browser.** The app ran in the same Python 3.11 container
against the test database. A throwaway account signed up and signed in;
the settings screen showed the new card at phone width; a wrong password
was refused and left the session intact; a blank password with a fresh
sign-in deleted the account, cleared the device storage, and the same
credentials then failed to sign in.

**Gates.** flake8 and black (pinned 23.12.1) are clean. bandit with CI's
config is clean at MEDIUM+, and pip-audit finds nothing. mypy reports 39
errors, the same 39 as `main`.

**Tests: 1788 passed, 12 skipped, 0 failed** (1719 on `main` before N1;
69 new), on Python 3.11 against a Postgres 14 built from empty.

### Same day — the default rate limit (D-055)

Adam took the proposed number. The production default is now 1,000
requests an hour and 10,000 a day, per account, up from 50 and 200. The
routes that spend money keep their own limits.

**Proved first, then fixed.** The new test failed at request 50 on both
realistic workloads (an evening of solving and reviewing, and a classroom
loading pages), then passed with the change.

**The finding underneath it.** The suite could never have caught this.
`config` is imported during collection, before the test fixture sets
`FLASK_ENV=testing`, so every test ran on development's 2,000/hour. The
new test builds the app in a separate process to get production's
numbers, and its first assertion checks that it really did.

**For Adam to check:** `.env.example` set `RATE_LIMIT_HOUR=50` and
`RATE_LIMIT_DAY=200` explicitly. If Render's environment was copied from
it, those override the new default. They should be deleted from Render,
or updated.


**Tests: 1793 passed, 12 skipped, 0 failed.** flake8, black, bandit clean; mypy unchanged at 39.

## 2026-11-27 — N2: the app shell and sign-in

The first native code. It is in a new private repository,
**`adam-elharouchi/AnalytIQ-App`**, on branch `claude/n2-shell-auth`
(D-057). Nothing in this repository's code changed. Built with Expo SDK
58, Expo Router and TypeScript, from the design agreed as D-056.

| In the app repo | What it is |
|---|---|
| `src/theme/tokens.ts` | APP_DESIGN.md §5 as code; the only file with raw colours or sizes |
| `src/components/Window.tsx`, `FloatingWindows.tsx` | the signature window; the drifting windows behind sign-in, still under Reduce Motion |
| `src/api/client.ts` | every request sends `X-AnalytIQ-App-Version` and the platform, uses a bearer token, refreshes once on 401, and turns a 426 into the update screen |
| `src/auth/tokenStore.ts` | tokens in the Keychain / Keystore, `WHEN_UNLOCKED_THIS_DEVICE_ONLY` |
| `src/auth/session.tsx`, `src/app/_layout.tsx` | the session restored at launch; signed-in and signed-out screens split by `Stack.Protected` |
| `src/app/(auth)/*`, `signin-link.tsx`, `reset-password.tsx` | sign in by link or password, sign up, forgot and reset password |
| `src/app/+native-intent.tsx` | routes this API's `/reset-password.html` email links to the app's screen |
| `app.json` | `com.myanalytiq.app`; `associatedDomains` and Android `intentFilters` for `/signin-link` and `/reset-password` |

Home, Scan, Solve and Decks are labelled placeholders until N3 and N4.
The icon is an "IQ" monogram drawn from shapes, so no font licence is
involved. It is a placeholder until Adam picks the final icon.

**Tests: 26 pass.** Each protection was broken on purpose, its test
watched fail, then restored:

| Broken on purpose | Test that failed |
|---|---|
| concurrent 401s each spend the refresh token | "renewed only once when several requests fail together" |
| a 5xx from `/refresh` signs the student out | "keeps the session when the refresh fails for a reason that is not the student" |
| version header dropped | "carries the app version, the platform and the bearer token" |
| 426 ignored | "reports 426 to the app with the store link" |
| a pending-approval account keeps its tokens | "an account awaiting approval is not signed in" |
| Keychain protection weakened to `WHEN_UNLOCKED` | "writes every secret with this-device-only… protection" |
| versions compared as strings | "1.9.0 below 1.10.0" |
| reset email path not rewritten | "routes the API's reset email to the app's screen" |

**Gates.** `tsc`, `expo lint` and Jest are clean, and the app repo's CI
runs all three plus `expo-doctor`. Locally, `expo-doctor` passed 19 of 20
checks. The twentieth needs Expo's API, which this machine could not
reach.

**Run in the iPhone Simulator** (iPhone 18 Pro, iOS 27.2) as a Release
build against production:

- **Sign-in screen.** Matches the mockup: the wordmark centred, the form
  in the `sign_in` window, the windows drifting behind.
- **Validation.** An empty submit shows "Enter the email address you
  signed up with."
- **Sign-up.** Opens and returns.
- **Reset link.** `analytiq://reset-password.html?token=…&email=…` was
  rewritten and opened the reset screen with the email shown.
- **Sign-in link.** `analytiq://signin-link?token=<made up>` reached
  production, which answered "That sign-in link is not valid.", shown in
  the window.
- **Fixed from the Simulator.** The reset screen had no way back to
  sign-in.

**Signed-in screens.** Adam signed in himself. After a rebuild the
session came back from the Keychain, and Home ("You're signed in,
Adam."), Scan and Settings (name, email, version) rendered correctly.
Sign-out was left alone; its logic is covered by the session tests.

### Same day — a dropped connection is retried once

Adam's second sign-in failed with "Can't reach AnalytIQ" while the server
was healthy. The Simulator's network log showed what happened:
- iOS reused an HTTP/3 connection that had died during about 70 s idle,
  with a VPN up.
- The request failed at once with `NSURLErrorNetworkConnectionLost`
  (-1005).
- iOS does not retry a POST itself.

The client now retries once, but only where repeating is harmless: every
GET, sign-in and the session refresh. Sign-up, magic-link requests, using
a single-use link and password resets are never repeated. They could
create a duplicate, send two emails or spend the link.

**Tests: 37 pass (11 new).** Each was broken on purpose and watched fail:
- no retry at all
- every POST retried
- sign-in not retried
- refresh not retried
- three tries instead of two

**Found: production does not offer email-link sign-in.**
`/api/auth/signin-methods` answers `{"magic_link": false}`, so the app
(and the PWA) shows only the password form. That means either
`FEATURE_EMAIL_NOTIFICATIONS` is off on Render or `RESEND_API_KEY` is
missing. It interacts with the `.org` sender problem in `CLAUDE.md`:
turning it on needs a sender on a domain Adam keeps.

**What it took to build on this Mac.** CocoaPods was not installed and
there is no Homebrew. The system Ruby is 2.6, too old for current
CocoaPods. It now runs from user gems: CocoaPods 1.15.2 with ffi 1.16.3,
activesupport 6.1.7.10 and concurrent-ruby 1.3.4 pinned, plus
`LANG=en_US.UTF-8` and `~/.gem/ruby/2.6.0/bin` on `PATH`.
`expo run:ios` then mistook the Simulator for a real iPhone and asked for
signing certificates. Building the generated `ios/AnalytIQ.xcworkspace`
directly worked. EAS cloud builds avoid all of this once Adam has an
Expo account.

## 2026-11-27 — Background jobs were broken in production (D-060)

Found by N3's first real scan from the native app, in the Simulator,
against production:
- the upload steps succeeded: create 201, signed URL 200, storage PUT 200,
  register 201;
- starting to read returned **500**.

The Render log at that second showed:

> `A rediss:// URL must have parameter ssl_cert_reqs …`

The Redis URL is TLS, and Celery refused it. Every background job was
failing, for the PWA and the professor platform as well. The Render
project also has no worker service at all.

| File | Change |
|---|---|
| `workers/celery_app.py` | `redis_tls_options()`: verified TLS (`CERT_REQUIRED`) for `rediss://` URLs, on broker and backend |
| `blueprints/student.py` | `_dispatch()`: a failed hand-off marks the job failed, restores the source's status, and returns 503 with a plain message. `_job_in_flight()`: a job `queued` over 15 min is written off so a retry can start. Applied to extract, generate and solve |
| tests | `tests/unit/test_job_dispatch.py` (9), `tests/integration/test_job_in_flight.py` (3), and three existing tests updated for the new in-flight row |

**Broken on purpose, each watched fail:**

| Broken | Failed |
|---|---|
| TLS settings removed (the production bug) | `test_celery_accepts_a_rediss_url` (reproduces the exact ValueError), `test_a_rediss_url_gets_verified_tls` |
| hand-off exception not caught | the three 503 tests |
| source status not restored | the three 503 tests |
| lost job still joined | unit and integration write-off tests |
| running jobs written off too | `test_a_long_running_job_is_left_alone`, `…actually_running_is_joined` |

**Tests: 1804 passed, 13 skipped, 0 failed** on Python 3.11 against a
fresh Postgres 14 (CI's pair, in Docker). flake8 and black (23.12.1) are
clean. mypy is unchanged at 39.

**Needs Adam, on Render.** Create the background worker: New →
Background Worker, this repo, `main`, with the start command from
`render.yaml` and the same environment as the web service. Until it
exists, jobs are queued correctly but nothing runs them.

## 2026-11-27 — N3 part 3 (server): "Ask about this card" (D-058)

| File | What it is |
|---|---|
| `blueprints/student.py` | `POST /cards/<id>/ask`; `source_title` and `source_page_id` on `/review/queue` |
| `services/student/ask.py` | input cleaning; the citation built from the page text, never taken from the model |
| `services/student/provider.py`, `prompts/ask_card.v1.md` | the call and its versioned prompt |
| `services/student/usage.py`, `config.py` | `questions_asked` counter and a daily cap of 30, failing closed |
| `migrations/025_student_questions.sql`, `docs/DATABASE_SCHEMA.md` | the counter column; the schema doc regenerated from a fresh database (one line changed) |

**Broken on purpose, each watched fail:**

| Broken | Failed |
|---|---|
| model's quote trusted | "not on the page is dropped", "too short" |
| model's spelling shown | "uses the page's spelling" |
| no daily limit | the 429 test and the count test |
| a failed answer counted | "model failure is 503 and costs nothing" |
| counter not incremented | unit count test and the real-database test |
| limit off by one | unit 429 and the real-database limit test |
| queue fields missing | "says which source and page" |

**Tests: 1810 passed, 13 skipped** on Python 3.11 against Postgres 14
(Docker), with 18 new: 13 unit, 2 integration on real Postgres under
RLS, 1 queue test, and 2 existing tests updated. flake8 and black are
clean. mypy is unchanged at 39.

Not yet tried against production. It needs cards, cards need scanning,
and scanning needs #74 and the Render worker.

## 2026-11-27 — N3 in the app: home, review, scan, ask

In adam-elharouchi/AnalytIQ-App, three stacked branches: `claude/n3-review`,
then `claude/n3-scan`, then `claude/n3-ask`.

- **Home and Review.**
  - The `due_today` window and recent scans.
  - The card window titled with its source and page, with ratings
    showing each next interval. "Again" comes back in the same session.
  - The due queue is kept in SQLite. Ratings made offline replay oldest
    first, and a definitely-refused rating no longer blocks the rest
    (D-059).
- **Scan.**
  - Camera or photo library, up to 50 pages. Photos are resized once to
    a 2000px long edge.
  - Upload goes straight to storage and each page is registered with the
    SHA-256 of the exact bytes sent.
  - A check screen shows each page beside its text and saves unsaved
    corrections before Make cards. It ends on "N cards ready".
- **Ask.** The chat under the ratings, with the server-verified citation
  or a "not from your page" label (D-058).

**Found in the Simulator and fixed:**
- **Photo access.** The app asked for full photo-library access, which
  the system picker never needs. A "Don't Allow" blocked adding photos
  entirely.
- **Daily-limit messages.** Every 429 showed "Too many tries", hiding the
  daily-limit messages (questions, scan pages) the server writes for
  students.

**Found in production:** background jobs were failing (D-060, PR #74),
and the Render worker service does not exist.

**Tests: 88 pass.** Every protection was broken on purpose. Two gaps came
out of that, the client retrying Ask and the client retrying reviews, and
both now have tests.

**Not yet seen on a device:** the review screen with real cards, and the
Ask chat. Both need a scan to finish, which needs #74 deployed and the
worker running.

## 2026-11-27 — The worker, and the pin it needed (D-061)

Merged #74 (job queue), #75 (Ask) and AnalytIQ-App#2 (N3). Production ran
migration 025 at 22:52 UTC.

**Created `analytiq-worker` on Render** for Adam: a background worker on
`main`, Production environment, $7/month (0.5 CPU, 512 MB). It runs the
start command from `render.yaml`. Adam pasted the web service's
environment himself; Claude does not enter secrets.

**It crashed on start:** kombu 5.7 against redis-py 5.0.1 (D-061). Fixed
by pinning `kombu==5.3.4`. A real worker then connected to Redis,
reported ready and answered a ping, in Docker.

**Tests: 1824 passed, 13 skipped** (Python 3.11 + Postgres 14). The new
dependency test fails with kombu 5.7 installed and fails with the pin
removed. flake8 and black are clean.

## 2026-11-27 — The first full run on production, and what it found

With the worker running (D-061), Adam's new Gemini key in place and credit
on its project, the native app ran the whole loop against production in
the Simulator:
- **Try again** on a failed scan started a new job, and the worker read
  the page in about 15 s;
- the check screen showed the photo beside accurate text;
- **Make cards** produced 6 items, with 1 dropped by grounding;
- **Review** showed the card window, the slide quote, **See the page**
  and real FSRS intervals;
- the rating was saved;
- **Ask** answered and its citation was verified against page 1.

Getting there exposed two production problems outside the code:
- **The Gemini key was disabled by Google as leaked** (403). Adam
  replaced it.
- **The key's project had no prepaid credit** (402). Adam added credit.

**Three bugs, all fixed:**
1. **A false "No cards yet" right after Make cards.** It was a read-order
   race in the deck route, fixed here (D-062) with a real-Postgres test
   that reproduces it. The app also has a safety net (AnalytIQ-App,
   branch `claude/fix-n3-bugs`): when a job says it made cards that the
   deck doesn't show yet, the app waits up to three more polls before
   saying none were made.
2. **Home looked stale after coming back to it** (app). Switching tabs
   did reload it; there were two other causes. First, a slow earlier
   answer could land after a fresh one and put old numbers back, so the
   newest request now wins. Second, Home never updated while a scan was
   still being read or made into cards. It now checks every 4 s while
   that is true and Home is on screen.
3. **The keyboard covered the Ask box** (app). The review screen now
   shrinks above the keyboard and scrolls to the box when the keyboard
   opens and when an answer arrives. Checked in a Release build on the
   iOS Simulator with the on-screen keyboard. Android is untested.

App tests: 95 pass. Each fix was broken on purpose and its test failed.

**Then the two left over (D-063):**
- **Failed jobs no longer show the vendor's error.** The worker stores a
  sentence ("AnalytIQ's reading service isn't answering right now. Your
  pages are safe; try again in a few minutes.") and logs the detail. Every
  route filters what it returns, so the three old production rows that held
  Gemini's 402 and 403 messages now read the same sentence too.
- **Maths reads as maths** in cards, slide quotes and Ask, converted in the
  app: `f′(x) · g′(x)`, not `$f'(x) \cdot g'(x)$`. The stored text is
  unchanged, so quote checks still run on the original.

**Tests: 1825 passed, 13 skipped.** flake8 and black are clean.

## 2026-11-28 — N4 part 1 (app): Decks (D-064)

The Decks tab is real now. It lists every scan, newest first, with what
each one produced ("3 pages · 12 cards · 1 question", or "nothing made
yet"), a status, and the date. The list updates every 4 s while a scan is
still being worked on, but only while the tab is on screen. A tap opens the
scan's deck, its check screen, or Solve (D-064 §1).

The deck screen shows each card and practice question with the sentence it
came from and its page. It also shows how many items were dropped because
they could not be traced to the page, with a list of what they were. On each
card the student can edit it, set it aside, or delete it after confirming.
While cards are still being written the screen checks every 2.5 s. If
writing failed, it shows the reason and a Try again button.

Avoided from the website: a scan still being read opened a deck whose
"Make cards" button could only fail. The app opens the check screen instead.

Seen on the iOS Simulator against production data. It showed four scans
left at "Reading…" by the queue outage, so the list now stops re-checking a
scan that has been in progress for over 30 minutes (D-064 §6). Those four
still can't be retried from the app: the check screen offers Try again only
after reading fails, not when it stalls. That is left for later.

No server changes. App tests: 148 pass. Each new rule was broken on purpose
and its test failed.

## 2026-11-28 — N4 part 2 (app): Practice (D-065)

A deck with questions now has a "Practise N questions" button. Practice
goes one question at a time. Multiple choice is a list to tap, numbers are a
number field, and short answers are free text. The server marks each answer.
The screen shows the verdict in words ("Correct", "Not quite", "2 of 3
points"). For each point it shows the student's own words that earned it, or
says plainly that a claimed point couldn't be found in what they wrote. Then
it shows the right answer if they weren't right, the explanation, and the
sentence from the page. The end screen totals partial marks.

An answer saved unmarked (daily marking limit, or the model down) is never
shown as wrong. The screen says where it went: Home now has an "Answers to
mark" list with a "Mark it now" button on each one.

No server changes. App tests: 170 pass. Seven rules were broken on purpose,
and each one failed its test. On the Simulator, the questions were opened
but no answer was sent, so production has no test attempts. Marking was
checked against a fake server only.

## 2026-11-28 — N4 part 3 (app): Solve (D-066)

The Solve tab is real now. The student takes or chooses one photo of a
problem and taps Solve it. The problem screen waits while it is solved,
then shows:
- the problem;
- how much was checked ("Every step checked", "Checked · AI corrected" or
  "Not fully checked", with "N of M steps computed");
- each step with its working and SymPy's result, or why it couldn't be
  checked;
- the computed answer.

When the AI's own answer disagreed with the engine, one sentence says what
the AI claimed. The answer shown is always the computed one. "Earlier
problems" lists past solutions. Problems in the Decks list open the same
screen, which can also try a failed solve again.

With this, N4 is complete: no "Coming soon" tab is left.

No server changes. App tests: 187 pass. Seven rules were broken on purpose,
and each one failed its test. On the Simulator, the tab and any existing
solutions were looked at, but no new solve was started (each is a paid AI
call), so the upload-and-wait path was checked against a fake server only.

## 2026-11-29 — Scans stuck since the outage can be retried (D-067)

Four production scans stayed at "Reading…" after the queue outage. A
read-only query showed why: each reading job was still `queued` from
2026-11-27 and had never reached a worker. The server's retry already
writes off such a job (D-060). The app just never offered one, because
nothing said the job was lost.

The reading, deck and solve status routes now say `stalled: true` for a job
queued more than 15 minutes, the same rule the retry uses. The app shows a
plain sentence and Try again on the check screen, the deck and the problem
screen.

Server: 1840 passed, 13 skipped. flake8 and black are clean. App: 192 pass.
Seven breaks, three server and four app, each failed a test.

Not yet seen on a phone: production only reports `stalled` once this is
deployed. After that, opening any of the four scans should show Try again.
Tapping it starts a real reading, which counts toward the daily page limit.

## 2026-11-29 — The four stuck scans retried; the Decks list refreshes them (D-068)

With D-067 deployed, all four scans stuck since the outage were retried from
the app. Each old job was written off ("This job never started. It was
retried."), a new one ran, and every page was read. One went on to make 11
cards. Production now has no scan left in progress and no open job.

The retries showed a bug in D-064 §6. The Decks list timed its 30-minute
"still in progress" window from when a scan was created, so a retried old
scan never refreshed and read "Making cards…" after the cards existed. The
list now carries `updated_at` and the app times from that.

Server: 1841 passed, 13 skipped. flake8 and black are clean. App: 193 pass.
Each side's fix was broken on purpose, and its test failed.

## 2026-11-29 — N5: reminders, offline decks, sync (D-069)

The app now reminds a student when cards are due, scheduled on the phone
itself, so no Apple push credentials or server scheduler are needed. A new
read-only route, `GET /review/forecast`, says how many cards will be due at
each of the next 7 reminder times. The app sets one notification per day
that has something due, re-plans it every time the app opens or a session
ends, and opens Review when the notification is tapped. Reminders are
offered once, after the first real review session, and can be changed in
Settings: on or off, and one of four times of day.

The Decks list and each deck are saved on the phone and shown, marked
offline, when there is no connection. Coming back to the app sends any
offline reviews, then re-plans the reminders.

Server: 1844 passed, 13 skipped. flake8 and black are clean. App: 214 pass.
Eleven breaks, three server and eight app, each failed a test. Seen on the
Simulator: the permission prompt, the Settings controls, and a delivered
notification opening Review. Not yet seen: a reminder planned from
production data, which needs the route deployed. Android is untested.

## 2026-11-29 — N6, the app side of submission (D-070)

**Delete account.** Settings now has Delete account, Apple's hard
requirement. Its own screen lists everything that goes and asks for the
password. Only after the server confirms does the app wipe the phone and
sign out. A refusal says plainly that nothing was deleted.

**Also added:**
- Privacy Policy and Terms links in Settings.
- A privacy manifest that matches what the app sends: email, name, page
  photos and study content, with no tracking.
- Automatic build numbers on EAS.
- A script that creates the reviewer account with a sample deck and no AI
  cost.

`docs/APP_STORE.md` holds everything Adam pastes into App Store Connect and
Play Console, the reviewer notes, and a draft privacy-policy section for
the student app.

Server: 1847 passed, 13 skipped. flake8 and black are clean. App: 219 pass.
Seven breaks, two server and five app, each failed a test. The integration
tests for the reviewer account now delete what they create, because
leftover cards had changed an analytics test's platform-wide totals.
Simulator: the new Settings rows and the delete screen. Deletion itself was
not pressed on Adam's account.

## 2026-12-26 — N6: the support page and the app's privacy section (D-071)

Both stores open a Support URL and a Privacy Policy URL before they approve
an app. `/support` was not a page: any unknown address shows the student home
screen with a success code, so nothing had flagged it. The privacy policy
dated from February and described only the professor platform.

**`/support`** answers six common questions in the app's own words and has a
contact form that works signed out. Messages are stored and appear in a new
Support tab in the superadmin dashboard. The inbox was already there, but no
tab opened it, so nobody could have read a message sent through the site.
`/support#delete-account` is the account deletion link Google Play
asks for.

**`/privacy`** opens with a section on the app: what a student gives us, what
goes to Google's Gemini, what stays on the phone, and how deletion works. It
also says what is kept after deletion, because a few things are: security
records, an unused password reset request, and support messages.

`SUPPORT_EMAIL` is a new, optional setting. Until it is set neither page
shows an email address.

**Left for Adam** (all in `docs/APP_STORE.md`): approve the wording, choose
the contact address, confirm the Gemini key is on a paid project, and settle
the minimum age, since the policy says 18 and the listing says 4+.

**Checked.** 1870 passed, 13 skipped, on Python 3.11 and PostgreSQL 14;
flake8 and black clean. 23 of those tests are new. Six deliberate breaks
each failed a test: removing the support page, removing the inbox's tab, dropping a disclosure from the
policy, renaming a field the script uses, removing the deletion link's
target, and making the form require a sign-in. In a browser at phone size: a
message sent signed out reached the database and the dashboard, and a failed
send kept what had been typed. That is also where the unreadable dark blue
links were found and fixed.

## 2026-12-26 — pypdf 6 to 7, for a crafted-PDF flaw

The security scan turned pull request 86 red on a flaw published after the
branch was written (CVE-2026-150312: a crafted PDF can use a very large
amount of memory). Students and professors both upload PDFs, so it applies
to us. The fix exists only in pypdf 7, so the pin moved from `>=6.21.1,<7`
to `>=7.4.2,<8`; the later 7.x releases close more flaws of the same kind.

This is shared code: professor chapters read PDFs with it too. We only open a
file, count its pages and read its text, and none of that changed in 7.

**Checked.** 1871 passed, 12 skipped, on Python 3.11 and PostgreSQL 14;
pip-audit, bandit, flake8 and black clean. The tests mostly mock the reader,
so seven real PDFs (276 pages) were also read with both versions. Every page
kept exactly the same characters. Only spacing moved: two files that used to
come out one word per line now read as sentences, and in one 93-page file
about 20 headings now run into the next word ("PolicyLast").

## 2026-12-26 — Home screen fixes and PDFs in the app (D-072)

**Home.** Recent scans show the first page and open when tapped: the deck,
the check screen or the solution, by the same rules as Decks. The streak and
"reviewed today" follow the student's own midnight, in the app and on the
website.

**PDFs.** The Scan tab has a third button. A PDF goes in a scan on its own,
up to 50 MB, and is titled after its file name unless the student types one.
Cards made from it open the page's text and the file.

**Found by using it, not by the tests:** a picture that failed once stayed
missing until the app restarted; a second tap on "PDF" while the picker was
opening failed silently; a deck opened from Home had a back button labelled
"Decks"; and signing out left picked PDFs and photos in the app's temporary
files. That last one was already true of photos. All fixed, each with a test
except the label.

**Worth knowing.** One request can hold three database connections at once
and `DB_POOL_MAX` defaults to 5, so two requests in one process can exhaust
the pool. Production runs sync workers, one request at a time each, so it
cannot happen there. It would if `gunicorn.conf.py` moved to threads.

**Checked.** 1912 passed, 12 skipped, on Python 3.11 and PostgreSQL 14;
flake8, black and bandit clean. pip-audit passes with one exception, for an
unreleased Pillow fix (see D-072); with it in place the scan was seen to fail
on an older Pillow and an older pypdf. 249 tests pass in the app, type check
and lint clean. 17 deliberate breaks on the server and 23 in the app each
failed a test. The time-zone tests were also run with the clock moved 13
hours, since what they prove depends on the hour. In the iPhone simulator,
against a local server run the way production is: pictures, taps, a normal, a
locked and an over-long PDF, cards from a PDF, a photo scan, and signing out.
Reading and card-making used a stand-in for Gemini. Android was not tried.

## 2026-12-26 — The app's Expo packages (D-073)

17 packages moved to the versions SDK 58 now expects, because the app's CI
runs `expo-doctor` and it had started to fail. No change of SDK.

**It broke one thing.** On the two screens opened from emails (sign-in link
and password reset), "Back to sign in" did nothing for a student who was
already signed in. Fixed, with tests that failed on the new packages first.

**Checked.** Type check, lint, 257 tests and `expo-doctor` (20 of 20), and an
iPhone simulator build: the signed-out screens, a sign-in link, both fixed
buttons, Settings and signing out. **Not checked** on the new versions:
Android, a real iPhone, and scanning, PDFs and review beyond their tests.

## 2026-12-26 — Deleting the app now signs the student out (D-074)

iOS keeps the saved sign-in when an app is deleted, so a reinstalled
AnalytIQ opened straight into the last student's account. The first launch
of a new install now clears it and shows the sign-in screen. Updating the
app keeps the student signed in.

**Checked.** Type check, lint, 266 tests (9 new) and `expo-doctor` (20 of
20). The new tests use real SQLite and a stand-in Keychain that outlives the
app's files. Eleven deliberate breaks each failed a test.

On an iPhone 17 simulator, with its real Keychain, a made-up student and a
stand-in server: the old version reinstalled opened the old account; the new
version reinstalled opened sign-in; updating from the old version to the new
one kept the student signed in; and so did closing and reopening the new
one. No native code changed, so this used the Release build made earlier the
same evening with each version's JavaScript put into it, not a fresh build.

**Not checked:** a real iPhone, an update delivered by the App Store, and
Android.

## 2026-12-26 — The worker, and Redis's monthly limit (D-075)

**What was wrong.** Scans, cards and solutions had not run since 11 December.
The worker had used up the free Redis plan by asking for work every second,
crashed when refused, and was suspended by Render. GitHub and the code on
`main` were fine.

**Built.** The worker asks far less often, waits instead of crashing if the
limit is reached, and reports its errors to Sentry.

**Checked.** 1925 passed, 12 skipped, on Python 3.11 and PostgreSQL 14;
flake8, black and bandit clean. Eight deliberate breaks each failed a test;
one test runs the real worker against a Redis that refuses everything. Also
by hand, on a real Redis: 2 idle requests in about 45 seconds, where the old
worker made about 65; jobs picked up in under 0.05 seconds; an outage, then
recovery with no restart; and a clean stop in 16 to 20 seconds.

**Not checked:** anything on Render or Upstash. The worker is still suspended,
and needs this deployed, the monthly limit reset, and a manual resume.
