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
