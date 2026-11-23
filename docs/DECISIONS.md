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
