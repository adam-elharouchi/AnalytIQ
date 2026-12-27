# AnalytIQ — working notes for Claude

Read this before touching anything. It is the short version of what took
several sessions to learn; `docs/DECISIONS.md` is the long version.

## What this repository is

Two products in one Flask application.

**The professor platform** — the original AnalytIQ. Course content, AI
exercise generation, grading, LTI/Canvas, multi-tenant SSO, superadmin.
Lives at **`/professor`**. It is **frozen**: it has real users and it is
not what we are building.

**AnalytIQ Mobile** — a student app being built on the same codebase.
Students photograph slides and notes; they get flashcards, practice
questions and step-by-step solutions traced back to the page they came
from. Lives at **`/`** and `/student/*`, built in numbered phases (1
through 6 are done). The spec PDF is not in this repository — Adam
supplies it.

### The URL structure (D-045)

| URL | Serves |
|---|---|
| `/` | the student app |
| `/home` | 301 → `/professor` (old bookmarks) |
| `/professor` | the professor platform |
| `/student/home` | 301 → `/` (old manifest `start_url`) |

An account that can use both products picks one at `/choose`, remembered
per device in `localStorage` under `analytiq.surface` (D-046). The
helpers for that live in `static/js/constants.js` — not `auth.js`, which
the student app does not load. Do not move them.

Both redirects are load-bearing: `/home` is in professors' bookmarks and
`/student/home` is the `start_url` of every phone that installed the app
before 2026-11-24. The manifest's `id` is still `/student/home` on
purpose — moving it would offer those phones a duplicate app rather than
an update.

## Two rules that do not bend

1. **Do not break the professor platform by accident.** It is
   *scheduled for removal* — Adam decided on 2026-11-25 that professors
   are no longer part of the product (see `docs/NATIVE_APP_PLAN.md`) —
   but removal is deliberate work that happens after the native app
   ships, not something to start because this rule softened. Until
   then it still runs, and it shares `core/`, `templates/base.html`,
   the auth layer and the database with the student app. If a change
   touches shared code, say what you checked.
2. **Never commit secrets.** No keys, tokens or passwords in code,
   tests, fixtures, docs or commit messages. `.env` is not committed.

## How Adam wants work done

From §16 of the spec, and it has held all the way through:

1. Summarise the plan and **wait for a go-ahead** before building.
2. Build it.
3. Run the tests.
4. Update `docs/DECISIONS.md` and `docs/BUILD_LOG.md`.
5. Explain what changed in plain language — not jargon, not a diff.

He merges by saying "merge". He will say "next phase" when he wants the
next one. Do not open a pull request unless he asks.

## Running things

```bash
# Full suite, the way CI runs it
TEST_DATABASE_URL="postgresql://postgres:postgres@localhost:5432/test_db?sslmode=disable" \
  python -m pytest tests/ -q --ignore=tests/e2e
```

Three tiers: `tests/unit` (75 files, mocked), `tests/integration` (15,
real Postgres), `tests/e2e` (6, excluded from CI).

**The gates, all four, before you push.** CI runs them on
`app.py config.py blueprints/ repositories/ core/ services/ workers/`:

```bash
python -m flake8 app.py config.py blueprints/ repositories/ core/ services/ workers/ --max-line-length=120
python -m black --check app.py config.py blueprints/ repositories/ core/ services/ workers/
python -m mypy app.py config.py blueprints/ repositories/ core/ services/ workers/ --ignore-missing-imports
```

mypy is `continue-on-error`. flake8 and black are not — both have turned
CI red on this project.

## Traps this environment sets

Five of these have cost a red CI run or a wasted hour. They are all the
same shape: local and CI differ.

| | Local container | CI |
|---|---|---|
| Python | 3.13 | **3.11** |
| PostgreSQL | 16 | **14** |

On Adam's Mac (Python 3.9, no Postgres) the reliable route is Docker:
`python:3.11-slim` with the pinned requirements against
`postgres:14-alpine`. That is CI's exact pair (see the N1 entry in
`BUILD_LOG.md`).

- **`black` on `PATH` is the wrong version.** It is 26.5.1; CI pins
  **23.12.1** (`requirements-dev.txt`). They disagree about formatting.
  Always `python -m black`, never bare `black`.
- **Run flake8.** It is easy to run black and bandit and think you are
  done. An unused variable (F841) turned CI red once.
- **Do not import something that is not declared.** `yaml` worked
  locally only because bandit depends on it; CI installs bandit in a
  separate job and the import failed.
  `tests/unit/test_declared_dependencies.py` guards this now.
- **flake8 can be red locally and green in CI on the same code**, and
  this one is not your fault. PEP 701 made f-strings tokenizable in
  Python 3.12, so on 3.13 the linter sees inside `f"{d.get('a','')}"`
  and reports E231; on CI's 3.11 it cannot. `blueprints/content_import.py`
  has four of these today. Before "fixing" a lint error in a file your
  change never touched, check whether it is one of these. They will
  become real the day CI moves to 3.12.
- **A fresh container has no usable Postgres role**, so tests that need
  a real database fail with `password authentication failed for user
  "test"`. Fix:
  ```bash
  sudo -u postgres psql -c "ALTER ROLE postgres WITH PASSWORD 'postgres';"
  ```
  then pass `TEST_DATABASE_URL` as above. Without it, `tests/unit`
  mostly passes anyway — which is how a database-dependent test ended up
  in the unit tier (`TestHealthReportsTheRealPool`).

## The architecture you need to know

**`core/student_db.py` is the only way into student tables.** It refuses
to open without a `user_id`, and it runs each transaction as the
`student_api` role with `app.user_id` set so the Row Level Security
policies from `migrations/017_student_rls.sql` apply. Two independent
layers: if the Python is wrong, Postgres still returns nothing. Do not
add an unscoped path around it.

**The analytics layer is the deliberate exception** — `services/student/
analytics.py` reads as the table owner, bypassing RLS, because a
platform-wide total scoped to one student is not a total. It returns
only counts, sums and ratios, and suppresses cohorts under 5.

**Do not validate what the model claims — construct the trusted field
yourself.** This is the single most important design rule in the student
code, and it recurs in every phase:

| Phase | The trusted field | Where it comes from |
|---|---|---|
| 3 | the source quote | located in the student's own text |
| 4b | the numeric answer | computed by SymPy, not read from the model |
| 4c | the mark | counted from evidence quoted out of the answer |

A model that says "the answer is 42" is a claim. A SymPy evaluation is a
fact. Ship the fact.

**SymPy runs in a forked child with a hard deadline** and exits via
`os._exit` so `atexit` cannot close the parent's pooled sockets.

## Prove the test catches the bug

When a test is meant to prevent a specific bug, **introduce the bug and
watch it fail**, then fix it and watch it pass. Say in the commit that
you did. A test that passes in both states is not protecting anything —
this project has shipped one of those (21 unit tests all passed against
a status value the database rejected, because every mocked cursor
accepts any SQL).

## Where the written record is

- **`docs/DECISIONS.md`** — D-001 … D-073. Every non-obvious choice with
  its alternatives and why. Read the recent ones before proposing a
  change to something it covers; append a new entry rather than quietly
  deciding differently.
- **`docs/BUILD_LOG.md`** — a dated entry per phase: what was built, what
  broke, what the tests say.
- **`docs/GAPS.md`** — the repo-wide audit, 16 findings.
- **`docs/ARCHITECTURE.md`**, **`docs/DATABASE_SCHEMA.md`**,
  **`docs/RUNBOOK.md`** — the professor platform.

## Git

Work on `claude/<branch>`, never commit to `main` directly. Push with
`git push -u origin <branch>`. If a pull request has merged, restart the
branch from the latest `main` rather than building on merged history.

## Open questions Adam has not settled

Do not decide these unilaterally; they are product calls.

- **App Store publication** is now the plan of record, not an open
  question: see `docs/NATIVE_APP_PLAN.md`. React Native + Expo, iOS and
  Android, with Flask kept as a pure API server. Not started. The
  sequencing decision in that document matters most — the web app is
  removed *after* the native app ships, never before.
- **Check Render for `RATE_LIMIT_HOUR` / `RATE_LIMIT_DAY`.** The default
  went from 50/hour to 1,000 (D-055), but `.env.example` used to set the
  old values explicitly, and a Render variable copied from it would
  override the new default.
- **The unit suite runs on development's rate limits**, because `config`
  is imported before `FLASK_ENV=testing` is set. A test that depends on a
  production default has to build the app in a subprocess
  (`tests/unit/test_default_rate_limit.py` shows how).
- **The `.org` domain expires on 5 January 2027 and Adam is not
  renewing it.** The access grants that named it are gone (D-047), but
  two things still point at it and need his action, not just a code
  change:
  - `MAIL_DEFAULT_SENDER` defaults to `adamelharouchi@myanalytiq.org`.
    When the domain lapses its DNS records go with it, Resend can no
    longer authenticate as that sender, and **magic-link sign-in stops
    working** — silently, since sends simply start failing. Needs a
    `.com` sender verified in Resend.
  - `MARKETING_HOST` and `templates/marketing.html` serve the `.org`
    institutional page. Dead once the domain goes; safe to delete.
  - If the live platform-owner account is on a `.org` address, it must
    move to `.com` or Render must set `PLATFORM_OWNER_EMAIL`, or owner
    powers are lost on the next deploy.
