# Decisions

One entry per decision: what was decided, what else was considered, why.
Newest last. Per `AnalytIQ_Mobile_Spec.pdf` §5 and §13.

---

## D-001 — Keep Celery; do not adopt RQ
**Date:** 2026-11-23 · **Phase:** 0 · **Decided by:** Claude Code, pending Adam's confirmation

**Decided.** Student background jobs run on the existing Celery + Redis setup.

**Alternatives.** Spec §6 specifies "RQ worker plus a Redis instance on Render."

**Why.** Celery is already deployed and tested: `workers/celery_app.py` has JSON
serialisation, UTC, 300s hard / 240s soft limits, `task_acks_late`,
`task_reject_on_worker_lost`, three routed queues, a beat schedule, and a
`DatabaseTask` base class that manages its own DB connection and has an
`on_failure` hook. `render.yaml` already defines the worker service, and
`GET /api/tasks/<task_id>` already exposes the status the spec's §5.5 needs the
app to poll. Running two brokers and two worker types on one Redis buys nothing
functional. Correct spec §6.

---

## D-002 — Isolation: code choke point *and* real RLS, in that order
**Date:** 2026-11-23 · **Phase:** 0 → 1 · **Decided by:** Adam

**Decided.** Phase 1 ships ownership enforced in application code behind a single
helper that requires `user_id` and fails closed without it, with the
cross-account test suite written before the feature code. Then, in the same
phase and before any real student data exists, Row Level Security goes
underneath it: a low-privilege database role plus a per-transaction
`SET LOCAL app.user_id`, with policies written against that setting.

**Alternatives.** (A) Code enforcement alone, matching how the rest of the
codebase works. (B) RLS alone. (C) Defer RLS to Phase 6.

**Why.** The audit found **zero** RLS policies in the existing schema: isolation
today is entirely in Python, over a pooled connection as one privileged role.
That means the spec's §6/§7 promise of "Row Level Security on every student
table" could not have been kept as written — a policy keyed on `auth.uid()`
evaluates to NULL here, because requests never reach Postgres as an end user.
Code enforcement alone is only as strong as code review. RLS alone ignores a
working codebase convention. Doing both now is cheap; retrofitting RLS after
students have uploaded material is not. Spec §7's wording gets corrected to
describe the mechanism actually used.

---

## D-003 — Keep the custom JWT auth; password sign-in for Phase 1, magic link in Phase 5
**Date:** 2026-11-23 · **Phase:** 0 → 1 · **Decided by:** Adam

**Decided.** The student app uses the existing JWT + bcrypt auth stack. Phase 1
ships on the current email + password flow. A magic-link grant is added to the
same JWT system in Phase 5.

**Alternatives.** Supabase Auth with email magic link, per spec §6. Magic link
in Phase 1.

**Why.** There is no Supabase Auth in this codebase; auth is custom JWT with
bcrypt, refresh tokens and `token_version` revocation, and it already defaults
new signups to the `student` role with a nullable `tenant_id` — so a student can
sign up today with no professor, class or institution. Two identity systems in
one app is the fastest way to break something. Password sign-in works now and
blocks on nothing; magic link needs `FEATURE_EMAIL` turned on and mail delivery
configured, which is Phase 5 work, not a Phase 1 dependency. Correct spec §6.

---

## D-004 — Keep the existing design system; build mobile layouts on top of it
**Date:** 2026-11-23 · **Phase:** 0 → 1 · **Decided by:** Adam

**Decided.** No HTMX, Alpine.js or Tailwind. The student app reuses
`static/css/styles.css`'s `:root` token block (99 tokens: palette, status
colours, font scale, line heights, radii, container width) and the existing
vanilla-JS conventions (`authFetch`, `api-client.js`, `ui-states.js`,
`offline-detector.js`). New mobile-first layouts go in `static/css/student.css`
and a new `student-base.html`; `base.html` and the existing page CSS are not
touched.

**Alternatives.** Spec §6 specifies Jinja + HTMX + Alpine.js + Tailwind. The
audit had suggested adopting all three, scoped to student templates.

**Why.** Adam's call, and the audit supports it: the existing stylesheet is
already tokenised and already has 768px breakpoints and a
`prefers-reduced-motion` block, so consuming the same tokens keeps the student
app visually the same product by construction and keeps one palette to change.
Three new libraries would be a second house style in one repo for no gain the
tokens do not already provide. The existing page CSS is desktop-first, so
student *layouts* are written mobile-first from scratch rather than retrofitted —
the style is reused, the layout is new. Correct spec §6.

---

## D-005 — Keep the chat bot, re-personed as a grounded study tutor
**Date:** 2026-11-23 · **Phase:** 0 → 4 · **Decided by:** Adam

**Decided.** The student app keeps the chat bot: the `POST /api/ai/chat` proxy
and the `conversations` / `conversation_messages` / `ai_agent_digest` /
`ai_agent_memory` tables and their API. The persona changes from
`CodeWriterAgent` to a study tutor, and it is grounded: it receives the page text
and the card as context, is instructed to explain rather than solve, and while a
"try it first" attempt is open it declines to reveal the final answer.

**Alternatives.** Drop the chat bot. Keep it ungrounded, as a general assistant.

**Why.** Adam's call to keep it, and the plumbing is good: the Gemini key stays
server-side, the model id is checked against an allowlist, per-user rate limits
are 20/minute and 100/hour, and a circuit breaker already opens after five
consecutive failures. Chat history, a digest and long-term memory already exist
per user. The grounding is not optional: an unrestricted chatbot beside a scanned
problem is an answer-copying machine, which would undo "try it first" and the
one-step-at-a-time reveal — the exact criticism spec §3 makes of Photomath-style
apps.

---

## D-006 — Gemini stays the only provider; fallback is a second Gemini model
**Date:** 2026-11-23 · **Phase:** 0 → 2 · **Decided by:** Adam

**Decided.** Gemini is the primary and, for now, only provider, on the existing
API key. The provider interface (`extract_pages`, `generate_items`,
`grade_answer`) is still built as spec §5.4 requires, but the fallback chain is:
primary Flash model → a second Gemini model → retry with backoff → a clear "try
again" state that never loses the scan.

**Alternatives.** Configure a second vendor (Claude or OpenAI) as the fallback
now. Skip the provider interface while there is only one provider.

**Why.** "Switch to the second provider" has nowhere to go with one vendor
configured, so writing it as if it did would be theatre. A second *model* is a
real fallback for the failure that actually happened at the Luxor demo — one
model or endpoint unavailable — and it costs nothing. The interface is still
worth building now because adding a vendor later then becomes a config change
rather than a rewrite, and because every AI call in the repo today is a hardcoded
`generativelanguage.googleapis.com` URL.

---

## D-007 — The daily page limit is measured, not guessed
**Date:** 2026-11-23 · **Phase:** 0 → 2 · **Decided by:** Claude Code, from Adam's ~$50/month budget

**Decided.** Phase 2 builds the token logging spec §5.6 and §7 already specify
(`jobs.tokens_in` / `tokens_out`, `ai_logs`), then one real lecture is run
through it and the daily page limit is set from the measured cost per page. Until
that number exists the limit defaults to a conservative 30 pages/day/user, plus a
global monthly spend cap that fails closed with a clear message.

**Alternatives.** Pick a page limit now from an assumed price. Run without a
limit during a small pilot.

**Why.** Extraction dominates cost — one vision call per page, so a 20-page scan
is 20 calls before a single card is written — and at ~$50/month the limit is the
mechanism that keeps the bill at $50, not a nicety. Guessing a per-page price
would produce a limit that is either needlessly tight or quietly expensive.
Image-fingerprint caching (`source_pages.image_hash`) matters more than it looks:
re-scanning the same slide deck should cost nothing.

---

## D-008 — Solve mode covers general math; unverifiable solutions are labelled, not trusted
**Date:** 2026-11-23 · **Phase:** 0 → 4b · **Decided by:** Adam

**Decided.** Problem mode handles general math, not only finance and statistics.
SymPy carries general symbolic and numeric work; finance stays as named Python
functions (NPV, IRR, regression, probability). A problem type the engine cannot
verify returns **unverified and labelled as such**.

**Alternatives.** Finance and statistics only at first, per spec §15 Q6's
narrower option.

**Why.** Adam's call. The verification rule from spec §8.5 does not relax for
generality: every step's expression is computed in code, the computed value wins
wherever it differs from the AI's, and `solutions.verified` is true only when
every step computes. Showing an unverified solution as if it were checked would
make this a chatbot guessing at algebra, which is the one thing the spec's
"rules decide, AI handles language" principle exists to prevent.

---

## D-009 — First subjects: business, finance and analytics
**Date:** 2026-11-23 · **Phase:** 0 · **Decided by:** Adam

**Decided.** Generation prompts and the first cohort target business, finance and
analytics material. This tunes the prompts; it is not a hard filter that rejects
other uploads.

**Alternatives.** Any subject from the start.

**Why.** It is the audience AnalytIQ already knows (spec §2), and a narrower
prompt produces better cards than a general one. A hard input filter would mean
classifying every upload and refusing some — a worse first experience than
generating slightly-less-tuned cards from a chemistry page.

---

## D-010 — Keep the AnalytIQ name
**Date:** 2026-11-23 · **Phase:** 0 · **Decided by:** Adam

**Decided.** The student app ships as AnalytIQ.

**Alternatives.** A separate consumer brand for the student product.

**Why.** Adam's call. One brand, one stylesheet, one domain, and the existing
name carries the Hult credibility the professor product built.

---

## D-011 — Short-answer rubric grading lands as Phase 4c, after MCQ and numeric
**Date:** 2026-11-23 · **Phase:** 0 → 4 · **Decided by:** Claude Code, pending Adam's objection

**Decided.** Phase 4 ships multiple choice and numeric grading, both scored in
code. The rubric-based short-answer grader follows as Phase 4c.

**Alternatives.** Ship all three answer types together in Phase 4.

**Why.** The audit found that AnalytIQ's existing "AI grading engine" grades
*code* — against stored test cases, else Gemini on captured output — and that
there is no rubric grader and no `rubric` column anywhere. Spec §8.6 assumed one
carried over; it does not. MCQ and numeric need no AI at all, so they deliver
most of the practice loop with zero AI spend while the budget is still
unmeasured, and they keep spec §12's numeric-tolerance test achievable early.
What does carry over is the *pattern*: deterministic scoring first, AI only when
code cannot decide, and record which one did it in `graded_by`.

---

## D-012 — Student ids are VARCHAR(255), not uuid
**Date:** 2026-11-23 · **Phase:** 1 · **Decided by:** Adam

**Decided.** Every student table uses `VARCHAR(255) PRIMARY KEY DEFAULT
gen_random_uuid()::text`, and `user_id VARCHAR(255) REFERENCES users(user_id)`.

**Alternatives.** Spec §7 says `id (uuid)`.

**Why.** `users` is keyed by the `user_id` string, not its `SERIAL id`, and every
existing table already keys this way. A native `uuid` column would not reference
`users(user_id)` without a cast on every join and every foreign key. Deviating
from the spec here is cheaper than deviating from the codebase.

---

## D-013 — Student tables are `student_`-prefixed in the public schema
**Date:** 2026-11-23 · **Phase:** 1 · **Decided by:** Adam

**Decided.** `student_sources`, `student_cards`, `student_exercises` and the
rest, alongside the professor tables in `public`.

**Alternatives.** The spec's bare names (`sources`, `cards`, `exercises`). A
dedicated `student` Postgres schema.

**Why.** Bare names would sit beside `class_exercises` and `exercise_attempts`
with nothing saying which module owns which. A separate schema is tidier still,
but it changes how every query and the migration runner address tables, and the
module boundary it would enforce is already enforced by the role and the
policies in D-015. The prefix buys most of the clarity for none of the risk.

---

## D-014 — All of spec §7 lands in one migration, not one per phase
**Date:** 2026-11-23 · **Phase:** 1 · **Decided by:** Adam

**Decided.** `016_student_schema.sql` creates all 13 student tables, including
`student_cards` (Phase 3), `student_card_state` (Phase 4) and
`student_solutions` (Phase 4b), which stay empty until then.

**Alternatives.** One migration per phase, creating tables as they are needed.

**Why.** The spec specifies these tables precisely enough to build now, an empty
table costs nothing, and one coherent schema is easier to read than five
fragments. Corrections the build turns up arrive as 018+ rather than as edits to
016, so a deployed database is never asked to re-apply a changed file.

---

## D-015 — RLS is enforced through a dedicated role, and is not forced on the owner
**Date:** 2026-11-23 · **Phase:** 1 · **Decided by:** Adam

**Decided.** `017_student_rls.sql` creates `student_api` (`NOLOGIN`,
`NOBYPASSRLS`), grants it DML on the student tables only, enables RLS on each,
and adds one policy per table keyed on `current_setting('app.user_id', true)`.
`core/student_db.py` runs every student query in a transaction that first
`SET LOCAL ROLE student_api` and then `set_config('app.user_id', …, true)`.
RLS is deliberately **not** `FORCE`d, so the owner role still bypasses it.

**Alternatives.** Enable RLS on the tables and leave it there — which is what
the Supabase dashboard's "Enable RLS" button does. Force RLS on the owner too.
A second connection pool connecting as a restricted role.

**Why.** AnalytIQ does not reach Postgres through Supabase's Data API; it
connects with psycopg2 as the role that owns these tables, and **a table owner
is not subject to its own policies**. Enabling RLS without a restricted role
would have produced a schema that looks protected — the dashboard warning goes
away — while every application query still read every row. That is a worse
outcome than no RLS, because it is believed.

Not forcing RLS on the owner is equally deliberate: migrations, maintenance
scripts and account deletion run as the owner and must keep working. The owner
path is trusted; the student path is not, and it is the only path that touches
student data at request time.

`SET LOCAL` rather than `SET` is what makes this safe on a pooled connection:
both the role and the setting are transaction-scoped, so a connection returned
to the pool carries neither to the next borrower. Verified in
`tests/integration/test_student_isolation.py`, which checks exactly that.

---

## D-016 — Three extraction paths, and a PDF with a text layer never reaches a model
**Date:** 2026-11-24 · **Phase:** 2 · **Decided by:** Claude Code

**Decided.** Extraction picks a path from what was actually uploaded:

| Input | Path | AI cost |
|---|---|---|
| PDF with a text layer | `pypdf`, page by page | **zero** |
| Page photos | one vision call per page | one call/page |
| PDF without a text layer | the PDF itself to the model | one call/source |

A page counts as having text only if it carries more than 40 non-whitespace
characters, and a PDF only if at least half its pages do — a scanner's
watermark or page number is not a text layer.

**Alternatives.** One vision call per page for everything, which is what spec
§8.1 describes. Rasterising scanned PDF pages locally with PyMuPDF or poppler
and sending images.

**Why.** Extraction is the dominant cost of the product and the budget is ~$50
a month (D-007). A lecture deck exported to PDF — the common case for the
business and finance students this launches with — costs nothing on the first
path. Sending the PDF itself on the third path avoids adding PyMuPDF or
poppler purely to turn pages into images, so **Phase 2 adds no new Python or
system dependencies at all**. The text-layer path invents no headings,
formulas or tables, because the text layer carries no structure and guessing
it would be the made-up data spec §5.2 exists to prevent.

---

## D-017 — Schema validation runs inside the retry loop, not after it
**Date:** 2026-11-24 · **Phase:** 2 · **Decided by:** Claude Code

**Decided.** `call_with_fallback()` takes a `validate` callback that runs on
the parsed response *inside* the per-model retry loop, so a syntactically valid
but unusable answer counts as a failure and triggers retry and fallback.

**Alternatives.** Validate after the call returns, which is where the check
started.

**Why.** Caught by a test. With validation outside the loop, a primary model
answering `{"pages": []}` once failed the whole job without the fallback model
ever being tried — the provider interface would have looked like it had a
fallback while not using it in one of the cases it exists for. The distinction
matters because "the model is unreachable" and "the model replied with
nonsense" need the same response: try the other one.

---

## D-018 — FEATURE_ASYNC_TASKS defaults on, and CI runs with it on
**Date:** 2026-11-24 · **Phase:** 2 · **Decided by:** Adam

**Decided.** The flag defaults to `True`, and CI sets it `True`.

**Alternatives.** Force async for student tasks only and leave the global
default off.

**Why.** A 20-page scan cannot run inside a request (spec §5.5). The professor
product is frozen, so flipping it globally has no live blast radius. CI
previously ran with it off, which meant the configuration that ships was less
exercised than the one under test — the kind of gap that produces a failure
only in production. `tests/unit/test_zz_app_reload.py` pinned the old default
and was updated with the reason rather than deleted.

---

## D-019 — Student extraction gets its own Celery queue
**Date:** 2026-11-24 · **Phase:** 2 · **Decided by:** Claude Code

**Decided.** `workers/student_tasks.py` routes to a `student_extract` queue,
and every worker command now names its queues explicitly with `-Q`.

**Alternatives.** Reuse the existing `ai_tasks` queue.

**Why.** A backlog of student scans should not sit behind professor work, and
the queue's concurrency is the natural throttle on AI spend. The `-Q` part is
a bug fix as much as a decision: the worker was started with no `-Q`, so it
consumed only the default queue, and the existing routes to `pdf_processing`,
`ai_tasks` and `emails` had **no listener at all**. That was invisible because
`FEATURE_ASYNC_TASKS` was off, so nothing was ever enqueued — but D-018 turns
it on, at which point a routed task with no consumer would simply never run.

---

## D-020 — The student is told how many items were dropped
**Date:** 2026-11-24 · **Phase:** 3 · **Decided by:** Adam

**Decided.** The deck screen reports how many generated items the grounding
validator rejected, with a sample of what was dropped and why.
`student_jobs.items_rejected` and `rejected_samples` persist it.

**Alternatives.** Spec §8.4 says rejected items are "logged, not shown" — i.e.
dropped silently.

**Why.** A dropped item is evidence the grounding check is working, and it is
the visible difference between this and any other AI flashcard app. Silence
would make a thin deck look like a weak lecture rather than a prompt problem.
A reject rate that climbs is something we want in front of a person, not in a
log nobody reads — it is also the measurement behind the spec §11 card-quality
target.

---

## D-021 — Cloze cards are constructed from the quote, not written by the model
**Date:** 2026-11-24 · **Phase:** 3 · **Decided by:** Claude Code

**Decided.** For a cloze card the model returns only `source_quote` and
`blank_text`. The front is built in code by blanking that span inside the
validated quote; the back is the span itself.

**Alternatives.** Let the model write `front` and `back` directly, as it does
for basic cards, and validate all three against each other.

**Why.** Adam's call to build both card types in Phase 3 raised the question of
how to ground a sentence with a hole in it. Letting the model write the front
gives three strings that can disagree with each other and with the page.
Constructing it means front and back reconstruct the source sentence *by
construction* — a whole class of invention becomes impossible rather than
merely detected. Cloze ends up with a stronger guarantee than basic cards,
which is the opposite of what it looked like going in.

---

## D-022 — Words are never normalised when checking a quote
**Date:** 2026-11-24 · **Phase:** 3 · **Decided by:** Claude Code

**Decided.** `services/student/validate.py` folds whitespace, Unicode
punctuation and case before comparing a quote to its chunk, and normalises
nothing else. No stemming, no synonyms, no fuzzy ratio. A quote under 20
characters is rejected regardless.

**Alternatives.** A similarity threshold, which is the usual approach and would
tolerate small model edits.

**Why.** The deciding case is in the tests: the page says "A project is
accepted when its NPV is **greater** than zero" and the model offers "**less**
than zero". That is 95% similar and means the opposite. Any ratio-based matcher
accepts it. "Close to something on the page" is precisely what a confabulation
looks like, so the only safe threshold is exact-on-words. The length floor
exists for the same reason: "NPV" appears on every page and grounds nothing.

---

## D-023 — Regeneration is scoped, batched, and never destroys the student's work
**Date:** 2026-11-24 · **Phase:** 3 · **Decided by:** Adam (regenerate), Claude Code (how)

**Decided.** Editing a page's text regenerates its cards. Three constraints
keep that from being expensive or destructive:

1. **Scoped** — only the chunks overlapping the edited pages are regenerated,
   not the whole source. Chunks record their page ids for exactly this.
2. **Batched** — a save marks the source stale; the run happens once, not per
   keystroke-save.
3. **Non-destructive** — a regeneration replaces only items that are neither
   `user_edited` nor carrying review history. A card the student rewrote, or
   has been reviewing for three weeks, survives.

**Alternatives.** No regeneration, with a manual button (cheapest). Full
regeneration of the source on any edit (simplest).

**Why.** Adam chose regeneration. Full regeneration would make every typo
correction cost a whole source, which at the Phase 2 budget is the difference
between a correction being free and a correction being discouraged. The
protection rule matters more than it looks: there is no review state until
Phase 4, but adding it afterwards — once students have streaks — is how you
lose their data. The rule goes in before there is anything to lose.

---

## D-024 — FSRS via the `fsrs` package, with SM-2 implemented rather than promised
**Date:** 2026-11-24 · **Phase:** 4 · **Decided by:** Claude Code

**Decided.** Scheduling uses FSRS through the `fsrs` package (pinned
`>=6.3.3,<7.0.0`) — the first new dependency since Phase 1. The spec names
SM-2 as the fallback "if it causes trouble"; it is written out in
`services/student/scheduling.py` and runs whenever FSRS is unavailable *or
raises*, not only when it is uninstalled.

**Alternatives.** SM-2 only, avoiding the dependency. FSRS with no fallback.

**Why.** FSRS is what the spec asks for and what the open-source ecosystem has
converged on. But a scheduler is on the critical path of the one thing that
brings a student back tomorrow, so "the library threw" must not mean "no
review today". The fallback is tested against the same two invariants as the
primary path, because it is the path least likely to be noticed if it breaks.

Note the package is `fsrs`, not `py-fsrs` as the spec writes it.

---

## D-025 — Two scheduling invariants are tested, not assumed
**Date:** 2026-11-24 · **Phase:** 4 · **Decided by:** Claude Code (spec §12)

**Decided.** Every scheduler path is held to: **Again comes back sooner than
Good**, and **a due date never moves backwards**. Both are asserted across new,
learning and mature cards, against FSRS and against SM-2. `review()` also
clamps a past due date defensively, so even a misbehaving scheduler cannot
produce the loop.

**Why.** These are the two failures that would be invisible in a demo and
corrosive in use. If the first inverts, the app postpones what you failed and
re-asks what you knew — it teaches backwards. If the second breaks, a reviewed
card lands back in today's queue and the session never ends. Neither throws an
error; both just quietly make the product worse, which is exactly the kind of
thing that needs a test rather than a careful reading.

---

## D-026 — Practice is graded in code, and the answer is never in the page
**Date:** 2026-11-24 · **Phase:** 4 · **Decided by:** Claude Code

**Decided.** Multiple choice is an exact match on the normalised option;
numeric is within the exercise's stored tolerance. Both run in code with no
model call and record `graded_by: "code"`. `GET /practice` deliberately does
not send `correct_answer`; it is revealed by the grading response, after the
student has submitted.

Numeric parsing is forgiving about *formatting* — `1,250.50`, `$1250.5`,
`1250.5%`, `(1250.5)` — and strict about the value.

**Alternatives.** Grade everything with the model, as the professor product's
AI grader does for free-text code. Send the answers with the questions and
grade client-side.

**Why.** This is the carried-over principle Phase 0 recommended keeping:
deterministic first, AI only where code cannot decide. It also makes practice
free to run, which matters at a ~$50/month budget. Forgiving the formatting is
the difference between marking finance and marking typing. Withholding the
answer until submission is simply so it is not readable in devtools.

Short answers stay unscored until Phase 4c (D-011) — recorded, not guessed at,
so the attempt survives to be graded later.

---

## D-027 — A Study card on the home page
**Date:** 2026-11-24 · **Phase:** 4 · **Decided by:** Adam (reported it), Claude Code (fix)

**Decided.** The student grid on `templates/index.html` gains a Study card
linking to `/student/home`.

**Why.** Adam opened the site after Phase 3 shipped and could not see any of
it. Nothing was broken: the student app had never been linked from anywhere,
because every phase deliberately avoided touching the shared navigation to
keep the frozen professor product undisturbed. The caution was right; the
consequence — three phases of work reachable only by typing a URL — was not.
One additive card in the student branch of the grid fixes it without touching
`base.html` or the professor pages.

---

## D-028 — Two domains, one deployment: .org is the front door, .com is the product
**Date:** 2026-11-24 · **Phase:** 4 · **Decided by:** Adam

**Decided.** `myanalytiq.org` serves a static institutional page; `myanalytiq.com`
serves the application. Both are the same Render service: `core/factory.py`
routes on the `Host` header. Every path on `.org` except `/` and `/static/*`
redirects to the same path on `.com` — 301 for GET, 308 for anything else.

**Alternatives.** Keep the GoDaddy forward (what was there). Put the frozen
professor product on `.org`. Two Render services.

**Why.** Adam's call to give the domains different jobs. The implementation is
shaped by one fact: the JWT lives in `localStorage`, which is per-origin. A
student signed in on `.org` would be silently signed out the moment any link
moved them to `.com`, and nothing in the product would explain why. Redirecting
everything keeps exactly one origin for the app, which removes that failure
mode rather than documenting it.

One service rather than two because a second deployment costs real money
against a ~$50/month budget, for a page that is four sections of static HTML.

308 for non-GET because a browser downgrades a 301'd POST to a GET and drops
the body — a form aimed at the wrong host would fail with nothing in the
response to say why.

Serving the frozen professor product on `.org` was rejected: it has no users,
and it would freeze a dead product into the infrastructure, leaving a domain
pointing at nothing the day it is deleted.

**Still to do by hand:** GoDaddy currently forwards `.org` to `.com`. That
forward has to be replaced with DNS pointing at the app for any of this to
take effect.

---

## D-029 — The model proposes expressions; the engine produces every number
**Date:** 2026-11-24 · **Phase:** 4b · **Decided by:** Claude (pattern set in Phase 3)

**Decided.** In solve mode the model returns steps of the form
`{"explain": ..., "expression": ...}` and nothing else. There is no field for
it to write a value into. `services/student/solve.py` parses each expression,
computes it with SymPy, and writes `result` itself. A `result` that arrives
from the model is stripped in `provider.normalise_solve`, before any other
code sees it.

**Alternatives.** Let the model show its working and check the final answer
only. Let it supply values and flag disagreements.

**Why.** This is Phase 3's source-quote rule applied to arithmetic: do not
validate what the model claims, construct the trusted field yourself. Checking
only the final answer leaves every intermediate number unverified, and those
are what a student copies into their own working. Stripping the field at the
earliest point means no code downstream has to remember that it is
untrustworthy — a rule enforced by the data shape rather than by discipline.

The visible consequence is `student_solutions.ai_answer` and
`computed_answer` being separate columns. A disagreement is a fact in the
database (`mismatch_logged`), not something resolved silently at write time.

---

## D-030 — Three outcomes, and "unverified" is a first-class one
**Date:** 2026-11-24 · **Phase:** 4b · **Decided by:** Claude

**Decided.** A solve ends as *verified*, *verified with the AI corrected*, or
*unverified*. An unverified solution is still stored, still shown, and the job
still reports `done`. `verified` stays false, `unverified_reason` names the
step that defeated the engine, and the UI marks that step specifically.

**Alternatives.** Fail the job. Hide unverified solutions. Show them without
distinction.

**Why.** Spec §8.5's point is that a problem the engine cannot check comes back
*labelled*, not silently trusted. Failing the job would either hide the
solution or lose it, and the student would learn nothing about which step was
the problem. Showing it undistinguished would make the green badge meaningless,
which is the difference between this and a chatbot.

Migration 020 adds `steps_total`, `steps_verified` and `unverified_reason` for
this: one boolean cannot tell "4 of 6 steps checked" apart from "nothing could
be checked".

---

## D-031 — SymPy runs in a child process with a hard deadline
**Date:** 2026-11-24 · **Phase:** 4b · **Decided by:** Adam (asked, chose the child process)

**Decided.** Every solution's expressions are evaluated in one forked child
process under a single wall-clock budget (`STUDENT_SOLVE_TIMEOUT_SECONDS`,
default 20s). Results stream back as each step lands, so a timeout keeps the
steps that finished. The child is killed with SIGKILL and exits via `os._exit`.

**Alternatives.** In-thread with a soft timeout (simpler, but a pathological
integral wedges a Celery worker). `signal.alarm` (unreliable off the main
thread, which is where a worker runs). A process per step (~100ms of startup
each, which would dominate the actual maths).

**Why.** SymPy is pure Python with no cooperative cancellation: some integrals
genuinely never finish. A hard deadline is the only bound that holds, and a
separate process is the only place a hard deadline can be enforced. The same
mechanism contains the parse risk in D-032, so one piece of machinery answers
two problems.

`os._exit` rather than a normal return is load-bearing and easy to lose: the
child is forked from a process holding a psycopg2 connection pool, and a normal
interpreter shutdown would run atexit handlers that close sockets the *parent*
is still using.

`fork` rather than `spawn` because spawn re-imports SymPy per solve, about a
second of pure waste; the code falls back to the platform default where fork
does not exist.

---

## D-032 — Expressions are screened before parsing, and parsed with no globals
**Date:** 2026-11-24 · **Phase:** 4b · **Decided by:** Claude

**Decided.** Two layers. First, `screen_expression` rejects anything outside a
character whitelist — no underscores, no quotes, no attribute access (a dot is
a decimal point and nothing else), no Python keywords, bounded length. Then
`parse_expr` runs with `global_dict={}` and an explicit `local_dict`, so a name
resolves only to something on the whitelist.

**Alternatives.** `sympify` on the model's string. Screening alone. An empty
global_dict alone.

**Why.** Parsing untrusted text with SymPy is `eval` with extra steps, and the
classic escape needs no imports at all:
`x.__class__.__bases__[0].__subclasses__()` walks from a Symbol to anything
loaded in the interpreter. Screening alone would be one regex mistake away from
code execution. An empty global_dict alone does not stop attribute access on a
parsed object. Together, either layer failing is survivable — and the child
process from D-031 is a third.

`tests/unit/test_solve_verify.py::TestScreening` is the regression suite,
written as attacks rather than as assertions about the implementation, so it
keeps its meaning if the screener is rewritten. One test deliberately bypasses
screening to prove the second layer holds on its own.

The practical cost: a step cannot assign variables, and no reachable function
may have an underscore in its name. Both are stated in the prompt, and
`test_finance.py` asserts the second so the constraint cannot drift.

---

## D-033 — A mark is grounded in the student's own words, and counted in code
**Date:** 2026-11-24 · **Phase:** 4c · **Decided by:** Claude (pattern set in Phase 3)

**Decided.** The marker is never asked for a score. It is asked, per rubric
point: *is this met, and which words of the student's answer meet it?* Then
`services/student/rubric.py` checks that those words really are in the answer
and computes `score = (points met AND evidenced) / (points total)`. A point
claimed without quotable evidence does not count.

**Alternatives.** Ask the model for a score and store it. Ask for a score plus
a justification. Grade client-side.

**Why.** Three failure modes of "is this answer right?", all invisible in the
output: **sycophancy** (a confident wrong answer reads as a right one),
**ungroundedness** (marking against criteria the rubric never had), and
**inconsistency** (the same answer scoring differently twice). Requiring a
verifiable quote removes all three at once — a confident wrong answer has no
words to quote, an invented criterion has no rubric point to attach to, and a
count of verified spans is the same on every run.

It is also the same contract as Phase 3 (source quotes) and Phase 4b (computed
values), applied a third time, reusing `validate.normalise` unchanged. Three
features now share one rule: *don't validate what the model claims, construct
the trusted field yourself.*

**The cost, stated.** This biases towards under-marking: a point the student
genuinely made, in words the model paraphrases rather than copies, is scored
as missed. For a study tool that is the right direction to err, and the
student is shown which point was not found and why. `ungrounded_claims` is
recorded on every attempt so a prompt that starts paraphrasing shows up as a
number rather than as a quiet drop in marks.

Detecting a pasted-back rubric was considered and left out: a student who
answers in the rubric's own words may well have understood it, and a rule that
cannot tell those apart would accuse some of them of cheating.

---

## D-034 — Short-answer marking gets its own daily cap, not a share of the pages
**Date:** 2026-11-24 · **Phase:** 4c · **Decided by:** Adam

**Decided.** `STUDENT_DAILY_GRADING_LIMIT` (default 40 answers/student/day),
counted in `student_usage_daily.answers_graded`, separate from the page
allowance. Only a real model call is counted: an empty answer decided in code,
and a marking refused by the cap, both cost nothing and consume nothing.

**Alternatives.** Count marking against the existing daily page limit. Mark on
demand only, when the student taps "mark this".

**Why.** Adam's call from the three options put to him. Marking is the first
student feature whose cost is per *interaction* rather than per page. Sharing
the page allowance would make two unrelated activities compete — a student who
marks ten answers could then not scan their lecture, for no reason they could
work out from the product.

What happens at the cap is the part that matters: the attempt is **saved and
unmarked**, which is a state the product already supports, and
`POST /attempts/<id>/mark` marks it later. Nothing the student wrote is lost.
The same path covers a model outage, because an outage is not a wrong answer
and must not score zero.

---

## D-035 — generate_items v2 emits rubric_points; v1's prose rubric still works
**Date:** 2026-11-24 · **Phase:** 4c · **Decided by:** Claude

**Decided.** The generation prompt is bumped to v2, which returns
`rubric_points` as an array of 2–4 checkable claims instead of v1's single
`rubric` string. Both shapes are accepted by the validator and both are
stored: the list in `rubric_points`, and a readable rendering in `rubric` so
that column keeps meaning what it always did. Exercises generated before today
are **not** migrated — `rubric.parse_points` splits their prose at read time.

**Alternatives.** A data migration that splits every existing rubric. Keep v1
and split at read time only.

**Why.** A one-off migration would have to guess at the split for rows nobody
has looked at, and guessing wrong would silently change what a student is
marked against — a worse failure than a slightly messier read path, because it
is invisible. Splitting at read time is reversible and inspectable.

v1 stays on disk because `student_ai_logs.prompt_version` points at it for
every item already generated, and deleting it would make that column a dead
reference.

Two to four points, not more: one point is a question that should have been
multiple choice, and more than four gives the student a wall of red for an
answer that was mostly right.

---

## D-036 — One declared list of source statuses, enforced at both ends
**Date:** 2026-11-24 · **Phase:** 4c follow-up · **Decided by:** Claude

**Decided.** `core.student_db.SOURCE_STATUSES` is the single list of values
`student_sources.status` may take. `_set_source_status` refuses anything not
in it, and an integration test reads the live CHECK constraint and asserts it
matches the list exactly, in both directions.

**Alternatives.** Add `'solving'` to the constraint and move on. Drop the
CHECK constraint so this cannot happen again.

**Why.** Phase 4b shipped `status = 'solving'` against a constraint that did
not allow it, which made `POST /sources/<id>/solve` a 500 and solve mode
non-functional in production. 1,542 tests passed, because route tests mock the
cursor and a `MagicMock` accepts any SQL.

Adding the value alone would fix this instance and leave the mechanism that
produced it. Dropping the constraint would trade a loud failure for a silent
one — a typo'd status would then be stored happily and break a query later.

The pair is what matters: the application-side guard turns a `check_violation`
several frames away into a clear error at the call site, and the test makes
the database and the code disagree *in CI* rather than in front of a student.
Demonstrated by reverting the constraint to its migration-016 form: 3 of the
9 tests fail.

The wider lesson is recorded here because it will recur: **a mocked cursor
proves nothing about SQL.** Anything that depends on a constraint, a column
existing, or a type needs a test against a real database.

---

## D-037 — The job bodies are tested against a real database, not a mock cursor
**Date:** 2026-11-24 · **Phase:** 4c follow-up · **Decided by:** Claude

**Decided.** `tests/integration/test_student_worker_jobs.py` runs
`extract_source`, `generate_source` and `solve_problem` against real
Postgres, mocking only the two things that leave the machine — `core.storage`
and `services.student.provider`. Every INSERT, UPDATE, CHECK constraint,
foreign key and RLS policy the tasks touch is actually executed, and the
assertions read rows back rather than inspecting calls.

**Alternatives.** Keep mocking `student_cursor` and add more unit tests. Add
a linter that checks SQL strings against the schema.

**Why.** `tests/unit/test_student_worker.py` patches `student_cursor` with a
`MagicMock`, which accepts any SQL at all: wrong column names, wrong
placeholder counts, values no constraint allows. It is a good test of control
flow and says nothing about whether the statements are valid. That is not a
theoretical weakness — it is why Phase 4b's `status = 'solving'` reached
production as a 500.

Demonstrated rather than asserted. With a column renamed to `rubric_pointz`
in the exercise INSERT, the new integration tests fail and **the 21 old unit
tests all pass**. With `_set_source_status(..., "finished")`, seven of the new
tests fail.

The unit tests stay. They are fast and they cover branches that are awkward
to set up for real (a storage outage, an exhausted retry budget). The point is
that they are no longer the only thing standing between a bad statement and a
student.

Coverage of `workers/student_tasks.py` went 59% → 78% as a side effect, which
is not the reason — the reason is that the uncovered lines were the ones that
write to the database.

---

## D-038 — Students land in the student app
**Date:** 2026-11-24 · **Phase:** 5 · **Decided by:** Adam

**Decided.** After sign-in, a student goes to `/student/home`; everyone else
still goes to `/home`. The installed app's `start_url` is the same
`/student/home`, so the website and the icon agree. The professor platform is
unchanged and still at `/home` for the accounts it is for.

**Alternatives.** Put every account in the student app. Build a separate
desktop-friendly student page for browsers and send only the installed app to
the mobile one. Keep `/home` for everyone and rely on the Study card (D-027).

**Why.** Adam's call, from three options. The product is now a student mobile
app, and until this change signing up for it landed you on a desktop page
built for marking other people's work, with the thing you came for reachable
only by finding a card in a navigation grid.

One surface rather than two because two student experiences is two to
maintain for a product with no users yet, and because `start_url` forces the
question anyway: the icon has to open *somewhere*, and anywhere other than
where the website sends you is a split that has to be justified every time
either one changes.

---

## D-039 — The service worker never caches the API, and can always be removed
**Date:** 2026-11-24 · **Phase:** 5 · **Decided by:** Claude

**Decided.** The app shell is cached cache-first; anything under `/api/` goes
to the network with no fallback, ever. The cache name carries a version and
activation deletes every other cache. `skipWaiting` and `clients.claim` make
a deploy take effect on the next navigation. A `selfDestruct` path unregisters
the worker and clears its caches, reachable from the settings screen.

**Alternatives.** Stale-while-revalidate on read-only API calls. No service
worker at all. Cache the API with a short TTL.

**Why.** A service worker is the only thing in this codebase that can break
the app for a person and *keep* it broken, because it outlives the page and
will serve its own stale copy after a deploy. Everything above is about
making that impossible rather than unlikely.

The API exclusion is absolute because a stale API response does not look
stale. A cached review queue shows yesterday's due cards as though they were
today's, and a cached deck shows cards the student deleted. A stale
stylesheet is visible; a stale number is not.

Writing the test for this found a real bug: `/sw.js` is a `.js` file, so the
static-asset hook in `core/factory.py` was overriding its `no-store` with
`public, max-age=86400`. A worker cached for a day cannot be replaced for a
day, which is the exact failure the header exists to prevent — one bad deploy
becoming a permanent one.

---

## D-040 — A magic link is hashed at rest and single use
**Date:** 2026-11-24 · **Phase:** 5 · **Decided by:** Claude

**Decided.** Magic-link tokens live in their own table, stored as SHA-256
hashes, valid once, and expiring in 15 minutes. The exchange marks the row
used before issuing anything, guarded by `WHERE used_at IS NULL`, so two
simultaneous exchanges cannot both succeed. It then goes through
`_issue_session` — the same function password sign-in uses.

**Alternatives.** Reuse the `password_resets` table. Store the token in plain
text, as `password_resets` does. Copy the account checks from `signin`.

**Why.** A magic link is a bearer credential: whoever holds it *is* signed in.
A table of plain live tokens is a table of live sessions, which is a very
different thing to find in a database dump than a table of password-reset
tokens — and so this does not copy that table's choice.

Its own table rather than a reuse because a reset token authorises *changing
a credential* and a magic link authorises *becoming the user*. One leaking
into the other's code path would be a privilege mistake nobody would catch in
a diff.

`_issue_session` was extracted from `signin` rather than copied for the same
reason: two sets of account-status checks is a bug waiting for someone to add
a status to one and not the other, and the shape of that bug is "a disabled
account can sign in through the side door". There is a test for exactly that.

SHA-256 rather than bcrypt because the token is 32 bytes from `secrets`, not
a human-chosen password: there is no dictionary to defend against, and the
exchange stays one indexed lookup.

---

## D-041 — Reviewing works offline; scanning says it cannot
**Date:** 2026-11-24 · **Phase:** 5 · **Decided by:** Claude

**Decided.** The review queue is kept in `localStorage`, so the app opens to
the cards that were due when it last had a connection. A rating that cannot
be sent is queued and replayed in order on reconnect, and the card advances
on screen immediately. Scanning checks `navigator.onLine` and refuses with an
explanation.

**Alternatives.** Full offline with a background sync queue for scans. No
offline support. Block the student on a card until the rating is accepted.

**Why.** Reviewing is the one thing a student does that genuinely happens
without a signal — a train, a basement library. It is also the only one that
*can* work offline: scanning needs a vision model, and solving needs SymPy on
the server.

Queueing a scan silently would be worse than refusing it. The student puts
the phone away believing the scan is under way and finds nothing later. The
refusal says what is wrong and what still works.

The server stays the authority on scheduling. A replayed rating goes through
the same endpoint, so FSRS computes exactly what it would have computed live;
only the arrival time differs.

---

## D-042 — Analytics read as the owner, and return only aggregates
**Date:** 2026-11-24 · **Phase:** 6 · **Decided by:** Adam (chose this over rollup tables)

**Decided.** `services/student/analytics.py` uses the ordinary pooled
connection — the table owner, which bypasses RLS — because a platform total
scoped to one student is not a total. What makes that safe is that the module
only ever computes counts, sums and ratios: there is no function in it that
reads a text column, so there is no endpoint above it that could return one.
Superadmin only, in its own blueprint, with group counts suppressed below
`MIN_COHORT = 5`.

**Alternatives.** Nightly rollup tables, so nothing reads across students at
request time. A second database role with `SELECT` on aggregates only.

**Why.** Rollups are safer in principle and were the other serious option.
They lose on two counts: they are a new write path, and they depend on a job
that can stop silently — and a stopped rollup job looks exactly like "no
activity", which is the one failure mode a dashboard must not have.

The risk this takes on is real and bounded: one module can see every row. It
is bounded by `tests/integration/test_analytics_privacy.py`, which seeds a
student whose every text field carries a unique marker, calls every endpoint,
and fails if the marker appears — plus a stronger test that fails on *any*
unexpected string, so a leak does not need the marker to be caught.
Demonstrated: adding a plausible-looking "recent errors" field that selects
`student_ai_logs.error` fails four of those tests.

Suppression below five is not security theatre. With three students in a
pilot, "active students: 3" next to a reject rate is a statement about three
identifiable people.

---

## D-043 — Cost figures need a configured price, or they report nothing
**Date:** 2026-11-24 · **Phase:** 6 · **Decided by:** Claude

**Decided.** `GEMINI_PRICE_PER_MTOK_IN` / `_OUT` are configuration with no
default. Unset, every cost field is `null` and the dashboard says "No data
yet — set GEMINI_PRICE_PER_MTOK_IN/OUT".

**Alternatives.** Hard-code today's Gemini prices. Default to a rough figure.

**Why.** `cost_per_page_usd` is not a curiosity — D-007 deferred setting the
daily page limit until a measured cost existed, so this number will be used
to make a decision. A figure derived from a stale hard-coded price would look
exactly like a measured one and quietly set the wrong limit. Model prices
change without announcements; a constant in the repository would be wrong
within months and nothing would say so.

The same reasoning produced `_ratio()` returning `None` rather than `0.0`
when there is nothing to divide. "No data yet" and "zero per cent" are
different facts, and a dashboard showing 0% for an empty pilot is lying in a
way that looks like information.

---

## D-044 — The manifest goes on the public entry pages, not on the professor platform
**Date:** 2026-11-24 · **Phase:** 5 (fix) · **Decided by:** Claude

**Decided.** `landing.html` and `login.html` link the web app manifest and
carry the `apple-touch-icon` / `apple-mobile-web-app-*` tags. `base.html`,
which every professor page inherits, does not.

**Why this came up.** Adam added `myanalytiq.com` to his iPhone home screen
and got a Safari bookmark back to the marketing page instead of the app.
iOS reads the manifest from whichever page you are standing on when you tap
Add to Home Screen, and until now only `/student/*` linked it — so the two
pages a person is most likely to be on when they decide to install offered
iOS nothing to install. No manifest means no `start_url`, no
`display: standalone`: a screenshot icon, the page title, and browser
chrome. It looked like the install had simply not worked.

**Why not base.html.** That is the obvious way to finish the job and it is
wrong. `start_url` is `/student/home`, so a professor who installed `/home`
would get an icon that opens the student app. Hence `extra_head` on the
sign-in page rather than the shared base, and a test asserting `/home` does
*not* link the manifest, so the shortcut stays closed.

**Alternatives.** Put it in `base.html` and accept the professor case. Give
the professor platform a second manifest with its own `start_url`. Leave it
on `/student/*` only and tell people to install from inside the app.

**Still open:** the three-URL problem underneath this. `myanalytiq.com` is
the professor marketing page, `/home` is the professor platform and
`/student/home` is the app, and `homeForCurrentUser()` sends any
non-student account to `/home` (D-038). Installing now lands on the app
wherever it was added from, but a signed-in professor-role account on a
phone still arrives at the desktop platform. That is a product call, not a
bug, and it is Adam's to make.

---

## D-045 — The root is the student app; the professor platform moves to /professor
**Date:** 2026-11-24 · **Phase:** 5 (fix) · **Decided by:** Adam

**Decided.**

| URL | Serves |
|---|---|
| `/` | the student app |
| `/home` | 301 → `/professor` |
| `/professor` | the professor platform |
| `/student/home` | 301 → `/` |

`templates/landing.html` — the marketing page for the professor platform
that used to sit at `/` — is **deleted**, not merely unrouted. Adam's
words: "that page is now useless because of the switch in goal and
product/service, delete it to stop the confusion."

**Why.** Adam installed the app on his phone and could not find it. The
root was a pitch for a product he is no longer selling, `/home` was the
professor platform, and the thing he was looking for was three segments
deep at `/student/home`. D-044 fixed the install; this fixes the
addresses. The URL a person types, shares or installs is now the product.

**Redirects rather than removals.** `/home` is in every professor's
bookmarks and `/student/home` is the `start_url` in the manifest of every
phone that installed the app before today. Both are permanent redirects,
so nothing that already exists in the world breaks. This is also why
Adam's original sketch — `/home` as the marketing page — was not built as
drawn: with the marketing page deleted there was nothing to put there,
and pointing it at `/professor` keeps the old bookmarks working instead
of landing them somewhere unrelated.

**The manifest's `id` deliberately did not move.** `start_url` is now `/`,
but `id` stays `/student/home`. `id` is how a browser decides whether it
already has this app installed; moving it would offer a duplicate rather
than an update to anyone who installed the app before today. There is a
test asserting it stays put, because changing it looks like tidying up.

**`/professor` is now a declared route.** It resolved before this change
too — but only because the catch-all in `register_frontend_routes` ends
in `render_template("index.html")` and no `templates/professor.html`
exists. That fallback now serves the student app, so without a real rule
the professor platform would have had no address at all.

**The catch-all's last resort changed** from the professor platform to
the student app. A mistyped URL used to land on `index.html`, which after
this change would take a student out of the app and into the other
product.

**What this cost.** Two CSP tests asserted that `/` contains an inline
`<script nonce=...>` matching the header. The student shell loads only
external scripts, so they now ask `/professor`, which inherits
`templates/base.html` and still has one. The security property under test
is unchanged; only the page exercising it moved.

**Not touched:** `templates/marketing.html`, the institutional page served
on `myanalytiq.org`. Different file, different domain, and the DNS switch
is still parked.

**Alternatives.** Keep `/` as marketing and accept that the app is three
segments deep. Put the marketing page at `/home` as originally sketched.
Serve marketing to logged-out visitors at `/` and the app to signed-in
ones — offered, and declined in favour of deleting the page outright.

---

## D-046 — A dual-access account chooses its product, once per device
**Date:** 2026-11-24 · **Phase:** 5 (fix) · **Decided by:** Adam

**Decided.** An account that can use both products is asked which one it
wants, at `/choose`, and the answer is remembered for that device. A
student account is never asked: it has one product, and offering the
other would be an invitation to a locked door.

| Account | After sign-in |
|---|---|
| student | `/` — the app, no question |
| anything else, no preference yet | `/choose` |
| anything else, preference set | `/` or `/professor` |

Switching is available in both directions and always records the
choice: a card in the student app's settings (hidden for students), and
a **Study** link in the professor platform's nav.

**Why ask rather than infer.** D-038 routed by role, which is why Adam —
a professor account — landed on the desktop platform when he was trying
to use the student app on his phone. Role cannot answer this: the same
person wants the app on a phone and the platform on a laptop. Asking is
the only thing that gets it right, and asking once per device is cheap.

**Per device, in localStorage, not on the user record.** The preference
genuinely differs by device, so a single server-side value would be
wrong on one of them. It also needs no migration and no endpoint. The
cost is that it does not follow you to a new browser, where you are
asked again — which is the correct behaviour anyway.

**Why the helpers live in `static/js/constants.js`.** That is not where
functions usually go. They are there because it is the only file *both*
shells load: `templates/base.html` for the platform,
`templates/student/_base.html` for the app, and `signin-link.html`
standalone. `auth.js` was the obvious home and is wrong — 18 templates
load it, the student app is not one of them, so the settings switch
would have thrown `ReferenceError`. Putting a copy in each would let the
key drift. There is a test asserting all three shells load
`constants.js` and that `auth.js` does not redefine the helpers.

**Both sign-in paths now share one rule.** Password sign-in and the
magic link each carried their own copy of the role check; the magic link
now calls `homeForCurrentUser()` like the form does. Two copies of a
routing rule is two rules.

**Alternatives.** Route by role and let Adam type `/` (D-045's residual —
works, but every professor who wants the app pays for it forever). Store
the preference on the user record. Show the chooser on every sign-in.
Infer from screen width, which guesses at intent from a proxy for it.

**Still open.** Nothing here changes what a *student* sees, and nothing
grants access: a student who sets `analytiq.surface` to `portal` by hand
still gets whatever `/professor` serves them, which is the platform's own
authorisation problem and unchanged by this.

---

## D-047 — Nothing grants access by naming myanalytiq.org
**Date:** 2026-11-25 · **Phase:** maintenance · **Decided by:** Adam

**Decided.** `detect_role_from_email()` no longer maps `@myanalytiq.org`
to superadmin, and `config.PLATFORM_OWNER_EMAIL` no longer defaults to
`aelharouchi@myanalytiq.org`. `.com` only, in both.

**Why now.** Adam is letting the `.org` registration lapse next month
rather than renewing it. The `.org` → `.com` migration D-045 referred to
is ending by expiry rather than by switchover, so the compatibility
clauses that existed to carry it are not just obsolete — they are a hole.

**What the hole was.** A domain nobody owns is a domain anybody can buy.
`detect_role_from_email` is reached on signup, so whoever registered
`myanalytiq.org` next could create any mailbox on it and get superadmin:

- **A new signup** lands as `pending_approval` (`blueprints/auth.py`),
  which parks it — but that `UPDATE` is wrapped in a `try/except` that
  only logs a warning, so a failure leaves an active superadmin.
- **An account that already exists** on a `.org` address is not parked at
  all. It is already approved, so a password reset or a magic link —
  neither of which needs the old password — delivers to the new domain
  owner's mailbox.
- **`PLATFORM_OWNER_EMAIL`** was the strongest version: it carries
  unrestricted superadmin, past the guards that stop one superadmin
  impersonating or deleting another.

**Why this is not confined to the product being retired.** Adam's first
read was that superadmin no longer matters after the pivot. It does:
`blueprints/superadmin.py:380` can impersonate **any** user, students
included, and the Phase 6 analytics layer deliberately reads past RLS
(D-042). Superadmin reaches the student product's data, so the grant had
to go whatever happens to the professor platform.

**Tested as a property, not two instances.**
`test_no_default_grants_anything_to_a_domain_we_do_not_own` fails if any
access-deciding default in `config.py` mentions `myanalytiq.org`, so the
next one added is caught rather than this exact pair being pinned. The
boundary of the suffix check is pinned too:
`a@myanalytiq.com.evil.test` and `a@notmyanalytiq.com` are students.

**Deployment note.** If the live owner account is on a `.org` address and
Render has no `PLATFORM_OWNER_EMAIL` set, it loses owner powers when this
deploys. Both fixes are the same one: move the account to `.com`.

**Not in this change.** `MAIL_DEFAULT_SENDER` still defaults to a `.org`
address, and `MARKETING_HOST` / `templates/marketing.html` still serve
the `.org` institutional page. Neither grants access; both need Adam's
action elsewhere (a verified sender in Resend, a Render variable) to be
worth changing, and they are tracked as open in `CLAUDE.md`.

---

## D-048 — The native app is React Native + Expo, not a Capacitor wrapper
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Adam (`docs/NATIVE_APP_PLAN.md`)

**Decided.** The iOS and Android apps are built with React Native and Expo,
against the existing `/api/v1` API. Flask stays as the API server.

**Alternatives.** Capacitor around the existing pages, which is what
`CLAUDE.md` assumed until #67. Fully native Swift and Kotlin.

**Why.** Recorded now because the plan names the choice but no entry did,
and it reverses an assumption written down in two places. Capacitor is
the fastest route onto a phone, because it ships the website, and that
is its problem. Apple turns away apps that are a website in a frame
(guideline 4.2). The things the plan exists for are also native, not
web: a real camera, tokens in the Keychain, local notifications. And
the pages are server-rendered with relative API paths, so wrapping them
needs the server's origin anyway. Swift and Kotlin would be two apps to
write for one developer. Expo builds both from one codebase, and EAS
signs iOS builds without a local Xcode setup.

---

## D-049 — Deleting an account takes a password, or a sign-in under ten minutes old
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Adam (chose this option), Claude (how)

**Decided.**
- **Two ways to confirm.** `DELETE /api/users/delete` accepts the
  account's password, or a token from a sign-in in the last
  `ACCOUNT_DELETE_REAUTH_MINUTES` (default 10).
- **Where the sign-in time comes from.** Only a real sign-in sets it:
  `_issue_session` stamps an `auth_time` claim, and both password and
  magic-link sign-in go through that function. A token from `/refresh`
  never carries the claim, and neither does an impersonation token.
- **A typed password is always checked.** The recent sign-in only
  replaces a password left blank.
- **A wrong password is 403, not 401.**

**Why the window.** Apple requires in-app deletion for any app with
sign-up. Every account has a password, but a student who only signs in
by magic link may have forgotten theirs, and sending them through a
password reset to delete is the kind of friction App Review rejects. A
fresh magic link proves who they are as well as the password does.

**Why not `iat`.** Every refresh mints a token with a new `iat`, so `iat`
says nothing about when the person last proved who they are. A stolen
refresh token would then become a fresh sign-in, and delete the account
unchallenged.

**Why a typed password is always checked.** Found by trying the screen
in a browser, not by a test. The first version skipped the check
entirely inside the window. A wrong password was ignored, and the
account was deleted. Someone who types a password expects it to be
checked. `test_a_wrong_password_is_refused_even_just_after_signing_in`
fails against that first version.

**Why 403.** Every client reads 401 as "your session ended". The web
app's `authFetch` refreshes, retries, gets 401 again and signs the
student out, so a typo ended the session it was meant to confirm. A
native app's request layer would do the same. The professor profile
page had this bug too. It is fixed by the same change, and `profile.js`
needs nothing because it already shows any error message.

**Not changed:** `PUT /api/users/password` returns 401 for a wrong current
password and has the same problem. It is the professor platform's screen
and out of N1's scope.

---

## D-050 — An account's files are deleted before its rows, and storage is read to the end
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Claude

**Decided.**
- **Files first.** Account deletion calls
  `storage.delete_student_files` before deleting the user row.
- **A failure stops everything.** If the files cannot be listed or
  removed, the endpoint returns 503 and deletes nothing.
- **Listing reads to the end.** It pages through the bucket and only
  removes once it has every path.

**Why.** Spec §12 and Apple both require deletion to cover files. Before
N1, the function that removes them existed from Phase 1 and was never
called, so every deleted account left its photos and PDFs in storage. The
database cascade cannot reach them; they are not rows.

Files go first because the other order fails worse. Rows first, then a
storage error, tells the student everything is gone. It also leaves files
that no account owns and nothing can find, because the user id that
named their folder no longer exists. Files first, then a database error,
leaves an account the student can simply delete again.

Paging was found while wiring this up. Supabase's `bucket.list` returns
one page (100 by default) and gives no sign there is more, so a student
with 101 scans would have kept the 101st. Paths are collected before any
removal, because removing while paging shifts the offsets and skips
files. Tested with 250 sources: going back to a single list call fails
2 tests.

---

## D-051 — A build can be told it is too old
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Claude

**Decided.**
- **The header.** A native app sends `X-AnalytIQ-App-Version` (and
  `X-AnalytIQ-Platform`).
- **The refusal.** Below `APP_MIN_VERSION`, any request is answered 426
  with `code: update_required` and the store link.
- **What stays open.** `GET /api/v1/app/config` (public) and
  `/api/health` stay reachable, so an old build can find out why.
- **What it never refuses.** No header, no minimum, or a malformed
  version is let through.

**Why.** A website updates on the next page load. An installed app does
not, and some phones will run an old build for months. Without this, the
first breaking API change leaves every old build with errors it cannot
explain. The gate runs before authentication, so an old build with an
expired token hears "update", not "sign in again", which would not help.

A malformed version passes because refusing it would lock a build out
over a mistake in its own header, and no server change could undo that
for phones that already installed it. Browsers never send the header,
so neither the web app nor the professor platform can meet the gate.

**Also proved.** `tests/integration/test_native_client_contract.py`
calls every `/api/v1/student/*` route as a phone does: bearer token
only, with no Origin, cookie or CSRF token. It asserts that no route
refuses the request at the door with 401, 403, 426 or a 5xx. The route
list is read from the live URL map, so new routes are covered without
anyone remembering to add them. Adding a gate that requires an Origin
header fails 4 of its 5 tests.

---

## D-052 — Rate limits count accounts, not Wi-Fi networks
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Claude, within the scope Adam approved

**Decided.**
- **Signed in.** Counted per account, from the verified token.
- **Signing up, signing in, emailed links.** Counted per IP *and*
  email, with the existing per-person rates. Each also has a looser
  per-IP ceiling: sign-in 100 per minute, sign-up and magic link 50 per
  hour, forgot-password 30 per hour.
- **Anything else.** A request with no valid token is counted per IP,
  as before.

**Why.** Every limit counted per IP. On campus Wi-Fi or a phone network
a whole class shares one address, so the fifth student to sign up in a
lecture room was refused for an hour. One student's polling also spent
the room's shared allowance. Per IP and email lets a student retry
their own password without affecting the person next to them. The IP
ceiling keeps one machine from trying unlimited addresses.

The token's signature is verified, so a key cannot be forged to borrow
someone else's allowance. Revocation is not checked here, because that
costs a database read. A revoked token is still counted against its own
account, which only ever limits that account.

**Found, and not decided here.** Production's *default* limit, which
applies to every route without its own, is 50 requests per hour (and 200
per day). That is measured, not inferred: with the limiter on, the 51st
request in an hour returns 429. Solve polls every 1.5 s for up to 80
polls, and the scan screen polls every 2 s. One student using the app
normally goes over 50 an hour, per account or not. Re-keying does not
fix that, and the number is a product call. Recorded in `CLAUDE.md` and
put to Adam.

---

## D-053 — The universal-link files are served from settings and 404 until set
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Claude

**Decided.** `/.well-known/apple-app-site-association` and
`/.well-known/assetlinks.json` are built from `APPLE_TEAM_ID`,
`IOS_BUNDLE_ID`, `ANDROID_PACKAGE_NAME` and
`ANDROID_SHA256_CERT_FINGERPRINTS`. They claim only the paths the
server emails: `/signin-link*` and `/reset-password*`, plus the `.html`
form the reset email still uses. Until the settings exist, both answer a
JSON 404.

**Why.** A magic link opens the app, not Safari, only if the domain
publishes this file. Otherwise the sign-in happens in Safari's storage
and the app stays signed out. Before N1 the paths were not routed at
all, so the frontend catch-all answered them with the student app's
HTML and a 200. Proved: with the routes removed, the association path
returns `200 text/html`.

A 404 until configured, rather than a file naming a placeholder app,
because Apple's CDN caches what it fetches. A wrong association
published early can outlive its correction.

A test asserts the emailed URLs still contain `/signin-link?token=` and
`reset-password.html?token=`. If either moves, the association must
move with it, or the email quietly goes back to opening Safari.

This also means **`myanalytiq.com` must keep serving these two paths**
after the plan's §7 rebuilds the site as a static marketing page.

---

## D-054 — One phone, one destination; the handover is a function, not a hole in RLS
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Claude

**Decided.**
- **The table.** Migration 024 adds `student_devices`, with the same
  RLS as every student table, and `POST`/`DELETE
  /api/v1/student/devices`.
- **One owner per phone.** `push_token` is unique across all accounts.
- **The handover.** One `SECURITY DEFINER` function,
  `student_claim_push_token(token)`, deletes *other* accounts' rows for
  exactly the token the caller presents.

**Why unique across accounts.** Alice signs out, Bob signs in on the same
phone. If tokens were unique per account, Alice's row would stay, and
her "your deck is ready" would keep arriving on Bob's phone.

**Why a function.** Bob registering the token needs Alice's row gone,
and RLS, correctly, does not let Bob see it. The options were:
- **An owner-level query in Python.** An unscoped path around
  `student_db`, which `CLAUDE.md` forbids.
- **Dropping the unique constraint.** That brings back the leak.
- **One narrow database function.** It can only delete, only rows
  matching a token the caller already holds (issued to the app on that
  phone), never the caller's own rows, and nothing at all without
  `app.user_id`.

It is still called through `student_cursor`. Its `search_path` is
pinned, and `EXECUTE` is granted to `student_api` only.

**Tested.** `tests/integration/test_student_devices.py`, real RLS.
Removing the call fails the handover test. Bob signing out with Alice's
token removes nothing, and the function refuses to run with no caller
set.

Nothing sends notifications yet; that is N5. Reminders for due cards are
better scheduled on the phone from each card's due date, which needs
no server and no scheduler. Server push is for "your deck is ready".

---

## D-055 — The default rate limit is 1,000 an hour, not 50
**Date:** 2026-11-25 · **Phase:** N1 · **Decided by:** Adam (took the proposed number)

**Decided.** The production default, which applies to every route without
its own limit, is 1,000 requests an hour and 10,000 a day, per account
(or per IP for a request with no token, per D-052). It used to be 50 an
hour and 200 a day. `RATE_LIMIT_HOUR` and `RATE_LIMIT_DAY` still
override it.

**Why.** Measured, not read off the config: with the limiter on, the 51st
request in an hour returned 429. One student's evening goes past that:
- solve polls every 1.5 s, for up to 80 polls;
- the scan screen polls every 2 s;
- every card reviewed is a request.

That limit also covered Render's health probe and every page load.

**Why 1,000.** A page load carries no token, so it is counted per IP, and
a classroom on one network shares that count. 1,000 covers fifteen
students opening the app thirty times each in an hour, which matches the
spec's pilot of 10–15. For one signed-in student it is about one request
every 3.6 s, sustained for an hour. The app polls faster than that only
while a job runs, and jobs end.

The routes that spend money (`/extract`, `/generate`, `/solve`,
`/attempt`, `/mark`, sign-up, the magic link) keep their own, much
tighter limits, and the daily caps (D-007, D-034) sit behind those. So
this number protects the server from a runaway loop, not the AI budget.

**Tested in a fresh process, because the suite could not test it at all.**
The unit suite imports `config` before anything sets `FLASK_ENV`, so the
whole suite ran on development's 2,000/hour. No test had ever exercised
the production default. `tests/unit/test_default_rate_limit.py` builds the
app in a subprocess with `FLASK_ENV=testing`, which is what production
gets, and plays two realistic workloads against it:
- an evening of solve polls and a 100-card review;
- a classroom loading pages.

Both fail at request 50 against the old numbers. A third test checks
that a runaway loop is still stopped, exactly at the configured number.

**Check in Render.** `.env.example` set `RATE_LIMIT_HOUR=50` and
`RATE_LIMIT_DAY=200` explicitly. If the Render service's environment was
filled from that file, those variables override this default and
production keeps 50. They should be deleted from Render, or set to the
new values.

---

## D-056 — The native app's look: the website's floating windows, given a job
**Date:** 2026-11-27 · **Phase:** N2 (design) · **Decided by:** Adam

**Decided.** The native app is built from the design system in
`docs/APP_DESIGN.md`, with `docs/design/app_mockup.html` as the reference.
Its signature is the frosted "IDE window" from the website hero
(`static/js/hero-bg-animation.js`): three traffic-light dots, a mono title,
glass over navy. In the app the window frames the student's own material.
A flashcard's title bar names its source page (`lecture_04.pdf · p.12`), a
solve result is `solve.py` with a verified mark, and home's due count is
`due_today`. Everything else is plain surfaces.

**The sign-in screen is the form inside a `sign_in` window** (mockup
version 1b), with the AnalytIQ wordmark centred above it and dimmed windows
drifting behind. Adam picked it over 1a, which had a plain form under the
windows. The form window itself does not move: a drifting text field is
hard to tap.

**Alternatives.**
- **The student PWA's flat look.** Rejected: it has the colours but none of
  the personality.
- **The website's windows as pure decoration, full of pandas code.**
  Rejected: that is the professor product's story, not a student's.

**One fix carried in.** Brand blue `#2569f4` as *text* is 3.3–3.7:1 on the
dark surfaces, below WCAG AA for small text. The app uses `#5b8cff` for
blue text and icons (5.0–5.6:1) and keeps `#2569f4` for fills. The website
has the same problem. It is not fixed there, because the web app is being
retired (`docs/NATIVE_APP_PLAN.md` §6).

**Dark only at launch.** The windows only read on navy. A light theme is a
later decision.

**Still open.** The app icon. The candidate is the "IQ" monogram, white on
brand blue, matching `static/favicon.svg`.

---

## D-057 — Bundle ID `com.myanalytiq.app`, in a repository of its own
**Date:** 2026-11-27 · **Phase:** N0 · **Decided by:** Adam

**Decided.**
- **Bundle ID.** The app's identifier is `com.myanalytiq.app`, used as
  the iOS bundle ID and as the Android package name.
- **Repository.** The Expo app lives in its own private repository,
  `adam-elharouchi/AnalytIQ-App`, not in this one.

**Why this ID.** It is reverse-DNS on the `.com`, which Adam keeps. The
`.org` lapses in December 2026 (`CLAUDE.md`). The ID has no hyphens,
which Android rejects, and no marketing name that might change. It
cannot change after release: a new ID is a new store listing, and the
app loses its installs and reviews. It is already the example in
`.env.example`.

**Why a separate repository.**
- **Separate toolchains and CI.** The app has its own (Node, Expo, EAS
  builds). This one is Python, and its CI gates (flake8, black, mypy)
  would have to learn to skip a JavaScript tree.
- **The web code is going.** `docs/NATIVE_APP_PLAN.md` §6 removes it
  after the app ships. A repository shared with the app would be
  mid-surgery the whole time.
- **Contract test.** The two repositories meet only at `/api/v1`, and
  `tests/integration/test_native_client_contract.py` guards that seam
  from this side.

**What it costs.** An API change and the client change that uses it land
as two pull requests rather than one. The 426 `update_required` gate
(D-051) and the `/api/v1` pin exist for this.

**Render settings this unlocks.**
- `IOS_BUNDLE_ID=com.myanalytiq.app`
- `ANDROID_PACKAGE_NAME=com.myanalytiq.app`

The `/.well-known` files still 404 until `APPLE_TEAM_ID` and the
Android signing fingerprint exist as well. Those need the Apple
Developer and Play accounts.

---

## D-058 — "Ask about this card": answers from the card's page, with a citation the server checks
**Date:** 2026-11-27 · **Phase:** N3 · **Decided by:** Adam (N3 go-ahead)

**Decided.**
- **The route.** `POST /api/v1/student/cards/<id>/ask` takes `{question,
  history}` and answers synchronously, like marking: one short call while
  the student waits.
- **The context.** The model sees the card and the extracted text of the
  card's own page. It is asked to quote the sentence it relied on.
- **The citation is built, not believed** (`services/student/ask.py`).
  The quote is looked up in the page text with the same check Phase 3
  uses for card quotes (`quote_is_grounded`). If it is found, the
  citation is the page's own spelling of those words. If it is not
  found, or is too short, there is no citation and the answer is
  labelled as not from the page (`from_page: false`). This is the
  project's main rule applied once more: ship the fact, not the claim.
- **Limits.** A daily cap, `STUDENT_DAILY_QUESTION_LIMIT` (default 30).
  It has its own counter, `student_usage_daily.questions_asked`
  (migration 025), and fails closed like the others. The route is also
  rate-limited to 10 a minute and 120 an hour. A failed model call costs
  nothing.
- **No conversation storage.** The app sends at most the last six turns
  for context. Nothing about the conversation is written except the
  counter and an `student_ai_logs` row (model, latency, prompt version),
  never the question or the answer.

**Why not store conversations.** It is less to secure, less to delete on
account deletion, and nothing in N3 needs history across sessions. That
can be added later if a reason appears.

**Why a separate cap, not the page or marking allowance.** Same reason as
D-034: one activity must not use up another's. A curious evening of
questions should not stop tomorrow's scan.

**Also.** `GET /review/queue` now returns `source_title` and
`source_page_id` for each card. Both are additive. The app titles each
card window with them and links to the page photo.

---

## D-059 — Offline review: refused ratings are dropped, only "try later" stops the replay
**Date:** 2026-11-27 · **Phase:** N3 (app, adam-elharouchi/AnalytIQ-App) · **Decided by:** Adam (N3 go-ahead)

The native app keeps the due queue in SQLite and replays ratings made
offline before the next queue loads, as the PWA does with localStorage.
One rule changes from the PWA.

**The PWA's bug.** `flushPending` stops at the first failed replay to
keep order, but "failed" included permanent refusals. A card deleted after
it was rated offline answers 404 forever, so every rating queued behind it
was stuck for good.

**Decided.**
- **Retried later:** a replay that fails for a transient reason. That
  means no connection, 401 (signed out; the refresh handles it), 408, 429
  or 5xx. The replay stops there, so order is kept and nothing is sent
  twice.
- **Dropped:** any other 4xx. The replay goes on.
- **Not changed:** offline ratings are timed by the server when they
  arrive, as the PWA's are. Sending the tap time would mean trusting the
  phone's clock, which is a separate decision.

Each rule has a test that fails when it is reverted. The tests are in the
app repository (`__tests__/review.test.ts`, `__tests__/useReview.test.tsx`).
## D-060 — Background jobs: TLS to Redis, a failed hand-off fails cleanly, a lost job can be retried
**Date:** 2026-11-27 · **Phase:** N3 (found testing the native app's scan) · **Decided by:** Adam (go-ahead)

*(D-058 and D-059 are reserved for N3's Ask endpoint and offline review
queue. They land with those pull requests.)*

**What was found.** A real scan from the iPhone Simulator against
production uploaded fine, then `POST /sources/<id>/extract` returned 500.
The Render log shows the cause:

> `ValueError: A rediss:// URL must have parameter ssl_cert_reqs`

- **The URL.** Production's `REDIS_URL` is `rediss://` (TLS). Celery will
  not build its Redis result backend from a TLS URL unless told how to
  verify the certificate. So every `.delay()` raised: every scan,
  generation, solve and queued email. That covers the PWA and the
  professor platform too, not only the app.
- **The order of writes.** The routes commit their job row *before*
  calling `.delay()`. When the hand-off failed, the job stayed `queued`
  and the source stayed `extracting` forever. A retry answered "already
  running" for a job no worker would ever receive.
- **No worker.** The Render project's Production environment has one
  service, the web app. The `analytiq-worker` that `render.yaml`
  describes was never created, so even a successful hand-off would sit in
  the queue. Adam is adding it. It is a paid Render service, so it is his
  call.

**Decided.**
1. **TLS in code.** `workers/celery_app.py` sets `broker_use_ssl` and
   `redis_backend_use_ssl` to `{"ssl_cert_reqs": CERT_REQUIRED}` whenever
   the URL is `rediss://`.
   - *Rejected: editing the URL on Render* to append
     `?ssl_cert_reqs=CERT_REQUIRED`. It works, but it is invisible in the
     repo and lost the next time the URL is copied from the provider.
   - *Rejected: `CERT_NONE`.* It is the common copy-paste answer and turns
     off the check that makes TLS worth having.
2. **A failed hand-off fails cleanly** (`_dispatch`). The job is marked
   `failed`, the source returns to the status it had, and the student gets
   a 503: "Reading and card-making aren't available right now. Your pages
   are saved; try again in a few minutes." This applies to extract,
   generate and solve.
3. **A lost job can be retried** (`_job_in_flight`). A job still `queued`
   15 minutes after creation never reached a worker, so it is marked
   `failed` and a retry starts a new one. A `running` job is never written
   off, because a worker has it. The source stuck in production by this
   test heals on its next retry.

**Tested.**
- One test builds Celery in a fresh process with a `rediss://` URL and
  touches the backend. That is the exact line that raised in production.
- Integration tests run `_job_in_flight` on real Postgres 14 under RLS.
- Each fix was broken on purpose and watched fail. The list is in
  `docs/BUILD_LOG.md`.

---

## D-061 — kombu is pinned alongside celery and redis
**Date:** 2026-11-27 · **Phase:** N3 (the first Render worker) · **Decided by:** Adam (asked for the worker)

**What happened.** The new `analytiq-worker` service built, went live, and
crashed on its first connection:

> `kombu.exceptions.VersionMismatch: Redis transport requires redis-py versions 6.1.0 or later. You have 5.0.1`

`celery==5.3.4` and `redis==5.0.1` were pinned. kombu, celery's
transport, was not, and celery 5.3.4 accepts any kombu below 6. So a
fresh install took the newest, kombu 5.7, which refuses redis-py 5. The
web service would have failed the same way on `.delay()`. No test opened a
Redis connection, so nothing noticed.

**Decided.** `kombu==5.3.4`, the release that goes with celery 5.3.4.
- Tested against a real Redis 7 with redis-py 5.0.1: kombu 5.3.4, 5.4.2,
  5.5.4 and 5.6.0 all connect, and 5.7 refuses.
- A real `celery worker` on 5.3.4 connected, reported ready and answered
  `inspect ping`.

*Rejected: upgrading redis-py to 6.x.* The web app uses it for caching and
rate limiting too. That upgrade should be done deliberately, with celery
and kombu moving together, not as a side effect of a crash.

**Tested.** `tests/unit/test_queue_dependencies.py` runs the exact check
kombu runs on connect, with no server, and checks that all three are
pinned. With kombu 5.7 installed it fails with the production error.
Without the pin it fails too.

---

## D-062 — The deck reads the job's status before its items
**Date:** 2026-11-27 · **Phase:** N3 (found in the first end-to-end run) · **Decided by:** Adam (go-ahead)

**What happened.** On the first full run of the native app against
production, Make cards finished with 3 cards stored, and the app said "No
cards came out of these pages".
- `GET /sources/<id>/deck` read the cards, then the exercises, then the
  latest generate job, as separate statements.
- Under READ COMMITTED each statement sees what was committed when it
  starts. The worker commits the cards and `status='done'` in one
  transaction.
- A poll that landed during that commit saw zero cards and then `done`.
  The app's rule, which is right, treats done-with-no-cards as a failure.

**Decided.** Read the job first, then the items. If `done` is visible, the
cards committed with it are visible to every later statement. The reverse
interleaving (job still `running`, cards already there) only means the app
polls once more.

*Rejected: REPEATABLE READ for the request.* `student_cursor` already
issues statements (role, `app.user_id`) before the route's first query.
`SET TRANSACTION` must come first, so this would mean changing the shared
student-isolation layer to fix one route. Ordering the reads fixes it
locally, and the comment in the route says why.

**Tested.** `tests/integration/test_deck_read_order.py` reproduces the
race on a real Postgres. A worker connection holds the cards and `done`
uncommitted, and commits straight after the request's first read past the
source row. On the old order it fails with exactly the production symptom.
On the new order it passes.

## D-063 — A failed job tells the student a sentence; maths is shown as readable text

**Context.** The first production run showed two things a student should
never see. When Gemini refused (out of credit, then a leaked key), the job's
`error` held the vendor's message verbatim, and the app showed it: "Every
model failed (tried: gemini-flash-latest, gemini-2.5-flash). Last error: ...
returned 402: Your prepayment credits are depleted." Separately, cards and
answers carried the model's LaTeX as raw text: `$f'(x) \cdot g'(x)$`.

**Decision — errors.** Two layers, so neither alone has to be perfect:
1. The worker writes a sentence for the student (`services/student/
   job_errors.py`: `SERVICE_DOWN`, `SOMETHING_WRONG`). The technical detail
   goes to the log with `exc_info`, which is where we read it. A job waiting
   to retry stores just `Retrying`.
2. Every route that returns a job's error passes it through `for_student`,
   which returns nothing unless the job has failed, swaps anything that
   starts like a vendor message for `SERVICE_DOWN` and anything that looks
   like a crash for `SOMETHING_WRONG`. That also covers rows written before
   this change, and any writer that drifts back to `str(exc)`.

Messages written for the student on purpose (the daily limit, a solver's
"the photo is too blurry") pass through unchanged. They are the explanation.

**Decision — maths.** Converted to Unicode text in the app (`src/lib/
mathText.ts` in AnalytIQ-App) rather than typeset. `f'(x) \cdot g(x)` reads
`f′(x) · g(x)`; `x^2` is `x²`; `\frac{a+b}{c}` is `(a+b)/c`. A lone `$` stays
money.

*Alternative considered:* full typesetting with MathJax rendered to SVG.
It is right for any formula, but it adds 1-2 MB to the app and slows long
cards. Two of 26 production cards contain maths, all of it inline. Adam chose
readable text first. Typesetting can be added later without undoing this.

**What doesn't change.** The stored text. Conversion happens only when it is
drawn, so the server's check that a quote really comes from the page
(D-058) still compares the original, and Ask history goes back to the server
exactly as the model wrote it. The check screen's editable page text is left
as stored: converting it would change what a correction saves.

**Tested.** Server: `tests/unit/test_job_errors.py` uses the exact
production 402 row, plus worker and route tests. Each layer was removed in
turn, and its tests failed. App: 27 converter tests, plus an Ask test that
the answer and citation are converted but history is not. Breaking each of
those failed a test. Seen on the iOS Simulator; the first run showed iOS
breaking the line between `g′` and `(x)`, fixed with a word joiner after
primes.

## D-064 — N4 part 1: Decks list and deck screen

**Context.** N4 replaces the app's two "Coming soon" tabs. Part 1 is Decks.
It is the website's sources and deck screens, built on routes that already
exist (`GET /sources`, `GET /sources/<id>/deck`, `PUT`/`DELETE /cards/<id>`).
The server is unchanged.

**Decisions.**
1. **A tap goes where the scan can move forward.** A scan with items in it,
   or one whose cards are being made, opens its deck. A scan still being
   read, or whose reading failed, opens the check screen, which waits for it
   or tries again. The website opened a deck with a "Make cards" button
   there, and that button could only return 409. A photographed problem
   opens Solve.
2. **Students can edit, set aside and delete cards.** "Set aside" is the
   API's `suspended`, renamed for students. Delete asks for confirmation
   first. An edit sends only the side that changed, so the other side keeps
   its text exactly. Editing shows the stored text, not the maths display
   (as on the check screen, D-063), so saving never rewrites LaTeX into
   Unicode.
3. **The deck does not show question answers.** It shows the question and
   where it came from. The answer belongs to Practice, after the student has
   tried (part 2).
4. **"Start review" is the normal review queue, not just this deck.** The
   queue route filters by course but not by source, and a new card is due
   straight away, so a fresh deck's cards are at the front of the normal
   queue anyway. A review of one deck only needs `source_id` on
   `/review/queue`. That is left until a student asks for it.
5. **Deleting a whole scan is left out.** It removes the photos for good.
   The route exists; the button can come later if it is wanted.
6. **The list stops checking on a scan stuck for over 30 minutes.** The
   first Simulator run showed four production scans still "Reading…" from
   the queue outage (D-060). Polling for those would have run every 4 s for
   as long as the tab was open. They still show "Reading…". Healing them is
   a check-screen job: the server already lets a lost job be retried, but
   the check screen only offers Try again once reading has *failed*, not
   when it has stalled.

**Tested.** App: the routing rules, the line under each scan, the deck's
states, and the deck screen against a fake API (edit, set aside, delete
after confirming, wait while cards are written, maths). Each rule was broken
on purpose in turn, and its test failed.

## D-065 — N4 part 2: Practice, and answers to mark on Home

**Context.** Practice is the website's practice screen, built on routes that
already exist: `GET /practice?source_id=`, `POST /exercises/<id>/attempt`,
`GET /attempts/unmarked`, `POST /attempts/<id>/mark`. The server marks every
answer. Multiple choice and numbers are decided in code. A short answer earns
a point only where quoted evidence appears in the student's own words
(phase 4c). The server is unchanged.

**Decisions.**
1. **The right answer is shown after answering.** Adam agreed to this when
   the N4 plan was approved. The website never showed it, though the server
   sends it once an answer is in. For multiple choice the right option turns
   green and a wrong pick red. For numbers and short answers it appears under
   the mark. It is not shown when the student was right, and it can't be
   shown for an answer saved unmarked, because the server withholds it.
2. **A saved, unmarked answer is never shown as wrong.** When the daily
   marking limit is reached, or the model is down, the server saves the
   answer unmarked and still returns 200. The app says "Saved, not marked
   yet", adds the server's reason, and says where the answer went: Home,
   under "Answers to mark". The website showed only the reason, in a small
   grey note.
3. **Answers to mark live on Home**, one "Mark it now" button each, one at
   a time. Each is a paid AI call against the daily limit, so the client
   never retries an answer or a marking automatically. A refusal shows the
   limit's own sentence.
4. **The score counts partial marks and leaves unmarked answers out.**
   "1.5 of 2", plus how many are waiting to be marked. The website counted an
   unmarked answer as zero in the total.
5. **The deck screen gains "Practise N questions"**, only when the deck has
   questions.

**Tested.** App: the marking words, where an unmarked answer goes, when the
right answer is shown, the totals, and the practice screen against a fake
API. That includes a send that fails, which keeps the student's answer on
screen. Each rule was broken on purpose in turn, and its test failed.

## D-066 — N4 part 3: Solve

**Context.** Solve is the website's solve screen. The routes already exist:
`POST /sources` with `mode='problem'`, upload and register one photo, then
`POST /sources/<id>/solve`, `GET .../solve/status`, `GET /solutions/<id>`
and `GET /solutions`. The model proposes the steps and SymPy computes every
result (phase 4b). The server is unchanged.

**Decisions.**
1. **The answer shown is the engine's.** The large "Computed answer" is
   `computed_answer`, the result of SymPy's evaluation. The model's
   `ai_answer` appears only in one sentence when the two disagreed. That
   sentence says what the AI claimed and that the computed answer is shown
   instead. A step's result uses SymPy's own LaTeX, converted for display
   (D-063).
2. **How much was checked is said first.** The badge reads "Every step
   checked", "Checked · AI corrected" or "Not fully checked", followed by
   "N of M steps computed". An unchecked step says why. An unverified
   solution is a finished solve, not a failure, and the screen treats it
   that way.
3. **One screen per problem, `problem/[sourceId]`.** It waits while the
   problem is solved and then shows the solution. It is also where the
   Decks list and "Earlier problems" open a problem, so a failed solve, or
   one that never started, can be tried again from there. The website's
   scan list linked to an empty Solve screen for every problem.
4. **Waiting has an end.** The screen checks every 1.5 s for about two
   minutes. After that it says the solve is taking longer than usual,
   carries on without the screen, and offers "Check again". A job marked
   done before its solution is visible keeps waiting, the same race as
   D-062.
5. **One photo, from the camera or the library.** It uses the system camera
   (`expo-image-picker`), not the multi-page scan camera. The Scan upload
   code is reused with `mode: 'problem'`. That sends a problem source and
   ends with `/solve` instead of `/extract`, and it refuses a second photo
   before anything is created.

**Tested.** App: the waiting states, the badge, the maths display, the
problem upload, and the problem screen against a fake API. The screen tests
cover the engine's answer over the AI's, retrying a failed solve, and
unchecked steps. Seven rules were broken on purpose in turn, and each one
failed its test.

## D-067 — A job that never started says so, and the app offers Try again

**Context.** Four production scans uploaded during the queue outage (D-060)
stayed at "Reading…" for good. All four jobs were still `queued` from
2026-11-27, with no page read: they never reached a worker. The server
already heals this. A retry writes off a job queued for more than
`JOB_LOST_AFTER_MINUTES` (15) and starts a new one. But nothing told the
app, so the check screen showed "Reading 0 of 2" and never offered the
retry.

**Decision.** The three status routes, `/sources/<id>/status`, `/deck`
(its `generation`) and `/solve/status`, report `stalled: true` for a job
that is still `queued` past the same 15 minutes. One SQL fragment,
`_STALLED_SQL`, serves all three, so they can't disagree with
`_job_in_flight` about what "lost" means. A `running` job is never stalled,
because a worker has it.

The app treats a stalled job as a stopped one, with its own sentence
("Reading never started — it got stuck on our side. Your photos are safe;
try again.") and the Try again button each screen already has. Try again
goes through the existing retry, which writes the old job off.

The field is additive. An older app ignores it, and the app treats a
missing field as not stalled.

*Alternative considered:* the app gives up after N polls with no progress.
That needs no server change, but it can't tell a lost job from a long queue,
and a student opening one of the four old scans would wait a minute to see
a button the server could offer at once.

**Tested.** Server: real Postgres 14 integration tests show the routes'
SQL calling a job stalled only when it is queued and old. A running job and
a fresh one are not. Three breaks each failed a test: calling running jobs
stalled, ignoring the age, and the deck never reporting it. App: reading,
card-making, the deck and solve each offer Try again on `stalled`, and
removing each check failed its test.

## D-068 — The Decks list times "still in progress" from the last status change

**Context.** D-064 §6 made the Decks list stop re-checking a scan that had
been in progress for over 30 minutes, so that the four scans stuck since the
outage would not poll forever. It timed that from `created_at`. Retrying
those four scans (D-067) showed the flaw. A scan created on 2026-11-27 and
retried today counted as long dead, so the list never refreshed it. Its row
said "Making cards…" after the cards were made, and "Reading…" after the
pages were read, until the student left the tab and came back.

**Decision.** `GET /sources` also returns `updated_at`. Every status change
stamps it: the extract, generate and solve routes when they start or restart
a job, and the worker when it finishes or fails. The app times the 30
minutes from `updated_at`, and falls back to `created_at` for an older
server. A retried scan is live again from the moment it is retried.

**Tested.** Server: a new integration test (`tests/integration/
test_sources_list.py`, the list's first test of any kind) runs the real SQL.
A scan created two days ago and retried now reports the retry time. Sending
`created_at` in its place failed the test. App: an old scan retried a minute
ago keeps the list checking, and timing from creation failed that test.

## D-069 — N5: reminders are scheduled on the phone; offline is saved copies plus syncing when the app comes back

**Context.** N5 in `docs/NATIVE_APP_PLAN.md` is "push notifications for due
cards" plus offline storage and sync. Three facts shaped it:
- Production runs no scheduler. The worker starts without Celery beat, so
  the two periodic tasks already defined never run.
- iOS delivers server-sent push only through APNs, with credentials from an
  Apple Developer account, which doesn't exist yet. It also can't be tested
  properly on the Simulator.
- Review already worked offline (D-041, D-059): the queue is saved on the phone
  and ratings are queued for later.

**Decision — reminders (Adam chose this, 2026-11-29).** The phone schedules
its own local notifications with `expo-notifications`.
1. The app asks `GET /review/forecast?at=<ISO>&at=<ISO>…` how many cards
   will be due at each of its next 7 reminder times. The phone sends its
   time zone with each instant, so the server never needs to know where the
   student is. The count is the review queue's: active cards, never reviewed
   or due by then.
2. One notification per day that has something due, such as "12 cards are
   due — about 4 minutes." Days with nothing due get none, and a reminder
   whose time has passed is never set.
3. The plan is recomputed on launch, whenever the app comes back to the
   screen, after a review session, and when Settings change. If the forecast
   can't be fetched (offline), the reminders already set are kept rather
   than wiped.
4. Permission is offered once, at the end of the first session with real
   reviewing, not at launch. Declining is remembered. Settings has an
   on/off switch and four times of day (default 18:00), and points to the
   phone's settings if notifications were refused there.
5. Tapping a reminder opens Review. Signing out cancels every reminder and
   forgets the settings, so nothing about one student's cards fires for the
   next person on that phone.

*Alternative considered:* server push via Expo's push service to the
`student_devices` table (D-054). It needs the Apple account, an always-on
scheduler on Render, and a real device to test. It can be added on top
later, for messages the phone can't know, such as "your deck is ready".

**Decision — offline.** The Decks list and each deck are saved on the phone
(SQLite, alongside the review queue) every time they load. With no
connection the app shows the saved copy with the line "You're offline —
showing what was saved on this phone." and stops re-checking it. A refusal
from the server (a deleted deck) is never covered up with an old copy.
Edits still need a connection and say so. Saved copies are cleared on
sign-out.

**Decision — sync.** On launch and whenever the app comes back from the
background, the app sends reviews made offline and then re-plans reminders,
in that order, so the counts include them. iOS background refresh runs when
iOS chooses, if at all, so it is not relied on.

**Tested.**
- Server: real Postgres 14 integration tests show the forecast counts
  matching the queue's rules, and a time in UTC+5 compared as the same
  instant. Three breaks each failed a test: counting suspended cards,
  dropping never-reviewed cards, and ignoring the time zone.
- App: eight breaks each failed a test. These include a reminder set for a
  time already past, a reminder on a day with nothing due, scheduling while
  switched off, wiping reminders when offline, offering before any
  reviewing, an old copy covering a refusal, re-planning before sending
  offline reviews, and polling a saved list.
- Simulator: the switch raised iOS's permission prompt, and the time choices
  appeared once it was allowed. A delivered notification showed as a banner,
  and tapping it opened Review.
- Not yet seen: a reminder scheduled from production data. That needs the
  forecast route deployed.

## D-070 — N6: account deletion in the app, an honest privacy manifest, a reviewer account with no AI cost

**Context.** Apple rejects an app that lets people create an account but
not delete it from inside the app. It checks that the privacy answers match
what the app does, and it needs a working login to review with. The server
already deletes an account completely (D-049, D-050). The app had no way to
reach that.

**Decisions.**
1. **Delete account has its own screen** (Settings → Delete account), so it
   is never one stray tap away. The screen lists what goes and asks for the
   password; a sign-in under 10 minutes old may stand in for it (D-049). It
   confirms once more, then calls `DELETE /api/users/delete`, which is never
   retried automatically. Only after the server says yes does the app wipe
   the phone (review queue, waiting reviews, saved decks, reminders) and
   sign out. A refusal (wrong password: 403; no password and an old
   sign-in: 400; files couldn't be removed: 503) leaves everything as it
   was and says "Nothing was deleted." Every student account has a password,
   because sign-up requires one, so the field is always shown.
2. **Sign-out and deletion share one "wipe this phone" step.** Each part runs
   even if another fails, because a half-wiped phone is the outcome to avoid.
3. **A danger button style** (red outline) for the one action that can't be
   undone, so it doesn't look like every other blue "go ahead".
4. **Privacy Policy and Terms links in Settings.** Apple wants the policy
   reachable in the app.
5. **The privacy manifest declares what leaves the phone:** email, name, page
   photos and other user content, linked to the account, for app
   functionality only, and no tracking. It is set in `app.json`
   (`ios.privacyManifests`) so Expo regenerates it identically on every
   build.
6. **EAS numbers the builds** (`appVersionSource: remote`,
   `autoIncrement`), so a rejected build is never re-sent with the same
   number.
7. **The reviewer account is created by a script, not by hand.**
   `services/student/review_account.py` creates a password account with one
   ready deck built from fixed text, so a review spends no AI calls and sees
   the same content every time. It refuses an existing email; it must never
   be able to touch a real student. The password comes from the
   environment.
8. **The submission pack** (`docs/APP_STORE.md`) drafts the listing, Apple's
   privacy answers, Google's data safety form, the reviewer notes, and a
   privacy-policy section for the student app. Nothing in it is published.
   The privacy text needs Adam's sign-off, and what only he can check is
   marked CONFIRM: whether Sentry is on, and whether the Gemini key is on a
   paid project, which doesn't use data for training.

**Not done.** Store screenshots. They should show the reviewer account's
sample deck, not a real student's scans, so they wait for that account to
exist.

**Tested.** App: deletion goes server first, then wipe, then sign-out; a
refusal wipes nothing; the messages say nothing was deleted; the wipe
finishes even when one part fails; the request is never retried. Breaking
each of those failed a test. Server: the reviewer sees a ready deck with 4
cards and 2 questions, an existing email is refused and left untouched, and
every quote is really on the demo page. Removing the existence check, and
changing a quote, each failed a test. Simulator: Settings shows About and
Delete account; the delete screen shows the list, the password field and the
red button. It was not pressed, since the only account signed in is Adam's.

---

## D-071 — `/support` and the app's privacy section: say only what is true, and work when signed out

**Date:** 2026-12-26 · **Phase:** N6 · **Decided by:** Adam (go-ahead),
Claude (how)

**Context.** Both stores open a Support URL and a Privacy Policy URL before
approving an app. `/support` had no page. Nobody had noticed, because the
catch-all route answers an unknown path with the student home screen and a
200. The policy was written in February for the professor platform and gave
no way to make contact.

**Decisions.**
1. **`/support` stands alone.** It uses the student styles without the
   professor navigation. Its reader came from a store page or the app.
2. **The contact form works signed out.** "I can't sign in" is the likeliest
   reason to be there. The existing `/contact` page sends signed-out visitors
   to `/login`, so the new page has its own small script and posts to the same
   `POST /api/contact`, which never needed a session.
3. **The address is a setting, and empty shows none.** `myanalytiq.com`
   receives no mail today and `.org` lapses on 5 January 2027. A form that
   works beats an address that bounces. `SUPPORT_EMAIL` adds one to both pages.
4. **The app's section comes first in the policy** and says it takes
   precedence for the app. The numbered sections keep their numbers.
5. **The policy names what outlives a deleted account:** security records
   (`audit_log`, and an unused `password_resets` row, which holds the email
   address) and support messages. The draft in the submission pack said
   everything goes. A test deletes a real account, then searches every table
   for the person. A table that keeps them without being disclosed fails it.
6. **It does not say whether Google trains on students' pages.** That depends
   on the Gemini key being on a paid project, which only Adam can see.
7. **The superadmin dashboard has a Support tab.** The inbox existed inside a
   section no tab opened, so nobody could read a message sent through the
   site. It now has its own section and tab, and shows each message in full
   instead of one 300-pixel line. The rest of the old section stays hidden:
   its "Online" badges are fixed text, not real checks. These are
   professor-platform files, changed because this is where messages arrive.

**For Adam.** Section 11 still says nobody under 18, while the listing is
rated 4+. That is a product and legal decision.

**Not done.** `POST /api/contact` has no rate limit of its own, only the
default (D-055), and nothing emails Adam when a message arrives.

---

## D-072 — Home shows real pages and the student's own day; the app takes PDFs

**Date:** 2026-12-26 · **Phase:** after N6 · **Decided by:** Adam (go-ahead),
Claude (how)

**Context.** Home listed recent scans with an empty box where a picture
belonged, and tapping one did nothing. The streak and "reviewed today" were
counted in UTC, so a student in New York who studied Monday at 6pm and
Tuesday at 8pm had a streak of 1. PDFs worked on the website and not in the
app.

**Decisions.**
1. **Small pictures are made on request and kept by the phone, not stored.**
   `GET /pages/<id>/thumbnail` cuts a 120 × 150 JPEG from the stored photo.
   The phone keeps it under the page's id, so each is asked for once. Storing
   a second file per scan would mean another thing to find and delete with a
   scan or an account, and old scans would have needed a backfill.
2. **The phone says which time zone it is in, and Postgres decides whether
   that is a real one.** `GET /home?tz=America/New_York`. A missing, malformed
   or unknown name counts in UTC as before, so older apps keep working.
   The website sends it too, so both show the same streak.
3. **A PDF page has no picture.** Its stored file is the whole document, so
   Home shows a page icon, and "See the page" shows that page's text with a
   button to open the file. `access-token` now says which kind a page is.
4. **The daily page limit is checked before a PDF is stored**, and a file
   longer than a whole day's allowance is told to split, because waiting
   until tomorrow would not help. Locked and damaged files say so.
5. **A refused PDF leaves nothing behind.** The app deletes the empty scan,
   which would otherwise sit in Decks as "Not started".
6. **Signing out clears pages from the phone.** The pickers, the resizer and
   iOS itself each keep a working copy of what was picked. Those, the small
   pictures and a scan not yet sent are deleted on sign-out and on account
   deletion. A PDF's copies also go once it has been sent.
7. **Pillow is a new server dependency**, only for the small pictures. It
   may open JPEG, PNG and WebP and nothing else, at most 25 megapixels.

**One exception in the security scan, approved by Adam on 2026-12-26.**
CVE-2026-137940 (published 22 December) covers every Pillow release, and the
fix is merged but not released, so the CI scan failed on it. It needs
`ImageMath` and a crafted TIFF; this code uses neither. `ci.yml` now ignores
that one advisory, with the reason beside it, and every other advisory still
fails the build. A test fails if our code ever reaches `ImageMath`. **Remove
the flag when a fixed Pillow is released**; `requirements.txt` already lets it
in. The alternative was to hold the branch until then. Pillow's July release
has over 40 advisories by now, so this will come up again; each one is a new
decision, not covered by this one.

**Not decided here.** The daily limit is 30 pages by default, which many
lecture decks exceed, although a PDF with real text costs no AI call to read.
A scan holds 50 pages; a longer PDF is cut, and the app says so.

---

## D-073 — The app follows Expo's expected versions, and leaves a closed screen by name

**Date:** 2026-12-26 · **Phase:** after N6 · **Decided by:** Adam (go-ahead),
Claude (how)

**Context.** `expo-doctor` gates the app's CI, and it fails when Expo
publishes newer patch versions than the ones installed. 17 packages were
behind, so any pull request would have been red.

**Decisions.**
1. **Update with `expo install --fix`, within SDK 58**, in a commit of its
   own. The alternative, telling `expo-doctor` to skip the version check,
   would hide the mismatches that crash native builds.
2. **Screens say where to go; they do not lean on the router's fallback.**
   The new `expo-router` ignores a move to a screen the student may not see,
   where it used to send them to the fallback. `reset-password` and
   `signin-link` now go to `/` when signed in and `/sign-in` when not. New
   code that leaves a guarded screen should do the same.

---

## D-074 — Deleting the app signs the student out; updating it does not

**Date:** 2026-12-26 · **Phase:** after N6 · **Decided by:** Claude, for Adam
to review

**Context.** iOS keeps an app's Keychain items when the app is deleted, and
the session lives there. A student who deleted AnalytIQ without signing out
and installed it again was still signed in. So was anyone they had lent or
sold the phone to without erasing it.

**Decisions.**
1. **The first launch of a new install clears the Keychain** before the
   session is read: both tokens, the user and the reminder setting. The
   splash screen stays up until that is done, so the old account is never
   shown.
2. **A new install is one whose database has no tables.** iOS deletes the
   app's own files with it, `analytiq.db` included, and keeps them through
   an update. No new dependency was needed.
3. **An update is recognised by what older versions already wrote.** Every
   version since N5 creates its review tables in that file the moment a
   student is signed in, so a student who updates always has them. A marker
   alone would have signed every updating student out once.
4. **If the database cannot be opened, read or written, the student stays
   signed in.** A session ends only on a definite "no".
5. **Recording the install and clearing the Keychain are one transaction.**
   Recorded but not cleared would leave the old account open for good.
   Cleared but not recorded would sign the student out again at the next
   launch.

**What follows from it.** `analytiq.db` must never be renamed without
carrying this check along: a new name looks like a new install, and the
update that made the change would sign everyone out. Both files that use the
name say so, and a test fails if they disagree.

**Accepted.** Someone who already reinstalled an older version and is signed
in through the leftover session stays signed in after updating, because that
looks like any other update. Versions before N5 made the tables only when
Review was opened. Neither affects a student: the app has never been
released. It has no Expo build project, this Mac has no signing certificate,
and the live server has no store address set.

**Android.** The same code runs there and should find nothing to clear,
because Android deletes this storage with the app. Not tried.

---

## D-075 — The worker lives within Upstash's free plan, and waits when it runs out

**Date:** 2026-12-26 · **Phase:** after N6 · **Decided by:** Adam (stay on the
free plan, go-ahead), Claude (how)

**Context.** Render suspended `analytiq-worker` on 2026-12-11 after it had
exited with status 1 every five minutes for hours. Production's Redis is
Upstash's free plan, 500,000 requests a month, and all of them were used.
Stock Celery asks for work every second and sends a message to other workers
every two, about 3.9 million requests a month with no jobs at all. Once
refused, Celery treats the error as unrecoverable and exits.

The worker's own logs from that day are gone. The cause rests on the web app's
logs, which show the refusal, and on reproducing the same exit locally.

**Decisions.**
1. **One request may wait 20 seconds for a job, not 1.** Redis answers the
   moment a job is pushed, so jobs start as fast as before. kombu hard-codes
   the 1, so `workers/redis_transport.py` overrides a private method; kombu is
   pinned (D-061), and a test fails if an upgrade changes that method. Not
   longer than 20, because an idle worker finishes its wait before it stops
   and Render kills it after 30.
2. **Gossip, mingle and heartbeats are off, in code.** They let several
   workers track each other, and there is one. In code rather than as flags,
   because Render's dashboard has its own copy of the start command.
   *If a second worker is ever added, this still works; they just will not
   see each other.*
3. **Abandoned jobs are looked for every 10 minutes**, not every 100 seconds.
   A job only counts as abandoned after an hour.
4. **Out of requests means wait, not exit.** `workers/consumer.py` retries
   every 15 minutes (`REDIS_QUOTA_RETRY_SECONDS`) and carries on when the
   limit resets. Any other Redis error still stops the worker.
5. **The worker reports to Sentry**, which only the web app did. One alert per
   outage. Local variables are not sent, because there they hold students'
   pages and answers. Needs `SENTRY_DSN` on the worker service.

An idle month is now about 150,000 requests. A job costs about 20.

*Rejected: a paid plan* ($10 a month, no request limit). Adam's call. It is
the fallback if real use outgrows this.

**Not decided here.** `core/factory.py` sets `RATELIMIT_STORAGE_URL`, but
Flask-Limiter 3.5 reads `RATELIMIT_STORAGE_URI`. So rate limits are counted in
each process's memory, while the log says "redis". Correcting the name would
spend Redis requests on every page view, so it needs its own decision.
