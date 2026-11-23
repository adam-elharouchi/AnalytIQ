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
