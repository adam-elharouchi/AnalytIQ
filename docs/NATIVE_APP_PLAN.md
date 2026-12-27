# AnalytIQ — the plan to become a native app

**Status:** N1–N3 done (2026-11-27); N4 done 2026-11-28; N5 done 2026-11-29; N6 in progress: app side built 2026-11-29, support page and privacy policy written 2026-12-26 (D-071), store accounts and listing are Adam's (docs/APP_STORE.md) · **Written:** 2026-11-25 · **Owner:** Adam

The decision, in Adam's words: AnalytIQ becomes a native iOS and Android
app. The professor platform goes away — "professors would no longer be a
thing." The website goes away with it, and comes back later as a
marketing page rather than the product.

This supersedes the first of the two rules in `CLAUDE.md`. Until the
removal below actually happens the professor platform still runs and
should not be broken *by accident*; after it, there is nothing to break.

---

## 1. The one thing this plan is not

Flask does not go away.

SymPy verification runs in a forked child process. Gemini is called with
a key that must never ship inside an `.ipa`. Row-level security is a
Postgres feature. Celery queues the extract, generate and solve jobs.
None of that can move to a phone.

What goes away is Flask *rendering HTML*. It becomes a pure API server,
which is most of the way to what it already is.

## 2. Why this is cheaper than it sounds

The expensive half of going native is usually designing and building an
API. That exists:

| | |
|---|---|
| `blueprints/student.py` | **32 routes** under `/api/v1/student/*` |
| Auth | JWT with refresh, `token_version` revocation, media tokens |
| Isolation | RLS via `student_api` + `core/student_db.py` |
| Jobs | Celery: extract, generate, solve |

And the split is clean. **Nothing in the student code imports a
professor blueprint** — checked; the only textual hit is a comment in
`services/student/provider.py`. The student side is ~6,600 of ~34,300
lines of non-test Python and stands on `core.auth`, `core.database`,
`core.extensions` and `core.student_db` only.

So this is a client rewrite — 9 screens, ~2,200 lines of browser JS —
against an API that already works, not a rebuild.

## 3. Sequencing: do not delete first

**Build the native app, ship it, then remove the web app.** Not the
other way round.

Removing the website first buys nothing and costs the only working thing
there is. The gap between "web app deleted" and "native app approved"
is 6–10 weeks of having no product at all, and App Store review can
reject on the first pass. The PWA costs nothing to leave running and can
serve real users while the native app is built against the same API.

The removal in §6 is therefore scheduled **after** submission, not
before.

## 4. N0 — decisions and accounts, before any code

- [ ] **Does the professor platform have live users, and what happens to
      their data?** Deleting coursework and class data is irreversible
      and may carry obligations (see `docs/SECURITY.md` and the FERPA
      material in the compliance docs). This has to be answered before
      anything is dropped, not after.
- [ ] **Apple Developer Program** — $99/yr. Needed before any build runs
      on a device.
- [ ] **Google Play Developer** — $25, one time.
- [ ] **Expo account** for EAS Build.
- [x] Decide the app's name and bundle identifier. Changing a bundle ID
      after release means a new app listing. **Decided 2026-11-27
      (D-057):** `com.myanalytiq.app` on both iOS and Android.
- [x] Where the app's code lives. **Decided 2026-11-27 (D-057):** a
      separate private repository, `adam-elharouchi/AnalytIQ-App`.

## 5. Building the app

### N1 — make the API mobile-ready *(backend only, no native code)*

> **Done 2026-11-25 — D-048 to D-054, `docs/BUILD_LOG.md`.** Account
> deletion removes files and works for magic-link users; a contract test
> calls every student route the way a phone does; `/api/v1/app/config`
> and a 426 gate for old builds; rate limits per account; a
> `student_devices` table; the `/.well-known` link files (404 until the
> Apple and Google settings exist).
>
> **What N2 needs from Adam first:** the bundle ID and Apple Team ID
> (N0). **What N1 turned up:** production's default rate limit was 50
> requests an hour, below one student's normal use; it is 1,000 now
> (D-055). Check that Render does not override it. **What the website rebuild in §7 must keep:**
> `/.well-known/*`, or email links stop opening the app (D-053).

- Confirm every student route works with a bearer token and no cookies;
  a native client sends no `Origin` the way a browser does, so check
  CORS and CSRF assumptions.
- Pin the client to `/api/v1`. This is exactly what the versioning
  alias was built for: the web surface can change while a shipped app,
  which cannot be force-updated, keeps working.
- Add a device-token table and a registration endpoint for push.
- **Surface account deletion in the app.** `/api/users/delete` exists
  but has no UI. Apple requires in-app account deletion from any app
  that allows account creation — this is a hard submission blocker, and
  it is usually found late.

### N2 — shell and auth

> **Built 2026-11-27 in `adam-elharouchi/AnalytIQ-App`, branch
> `claude/n2-shell-auth` — see `docs/BUILD_LOG.md`.** Expo SDK 58, the
> D-056 design system, sign-in by link or password, tokens in the
> Keychain, the 426 update gate. Email links switch on once Render has
> `APPLE_TEAM_ID` and the Android fingerprint. **Before submission:**
> account deletion in the app's settings (N4).

- Expo project, navigation, tab bar.
- JWTs into **expo-secure-store** (Keychain / Keystore), *not*
  AsyncStorage. `localStorage` was acceptable in a browser; on a device
  a token at rest in plain storage is not.
- Sign in, sign up, refresh. Magic links become **universal links** that
  open the app rather than a browser.

### N3 — the core loop: scan → extract → review

- `expo-camera` for capture. A real camera UX instead of a file input is
  the largest single quality jump over the PWA.
- The review screen and its FSRS ratings — the highest-value screen in
  the product.
- Offline queue in SQLite. The logic in `static/js/student-review.js`
  ports as-is; only the storage layer changes.

At the end of N3 there is something real on a phone. This is the
checkpoint worth aiming at before committing to the rest.

### N4 — solve and practice

The remaining screens, once the patterns from N3 are set: `solve`,
`practice`, `deck`, `sources`, `check`, `settings`.

### N5 — the native features that justify the app existing

- **Push notifications for due cards.** FSRS already computes exactly
  when each card comes back, so the scheduling data is sitting in the
  database. This is both genuinely useful and the strongest answer to a
  reviewer asking why this is not a website.
- Offline-first storage and background sync.

### N6 — submission

| | Apple | Google |
|---|---|---|
| Cost | $99/yr | $25 once |
| Review | strict, days | lighter |
| Also needs | privacy nutrition labels, in-app account deletion, a demo account for reviewers | data safety form |

**Sign in with Apple** is mandatory only if the app offers third-party
login. `blueprints/sso.py` is institutional SSO for professors, so if
students get only email/password and magic links, this does not apply.
Keep it that way for launch.

If the app ever charges for anything digital, it must use in-app
purchase, and Apple takes 15–30%.

## 6. Removing the professor platform *(after §5 ships)*

Cleanly separable, so this is deletion rather than surgery.

**Goes.** `superadmin.py` (1,832 lines — but see below), `tenant_admin.py`
(1,307), `classes.py` (1,094), `lti.py` (1,052), `sso.py` (846),
`chapters.py` (796), `portfolio.py` (776), `exercises.py` (643),
`content_import.py` (633), `ai.py`, `flywheel.py`, `platform.py`; the 26
non-student templates; the code-execution sandbox; and the matching
services, repositories, migrations and tests.

**Stays.** `core/` (auth, database, extensions, student_db, email),
`blueprints/student.py`, `student_analytics.py`, `auth.py`, `users.py`
(the parts the app uses — profile, account deletion), `health.py`,
`services/student/*`, `workers/student_tasks.py`.

**Note on superadmin.** The *role* survives even though the professor
platform does not: `blueprints/student_analytics.py` is gated on
`@require_super_admin`, and that is the Phase 6 dashboard for the
student product. What goes is the professor-facing surface, not the
concept of an administrator.

**Dead once the web app goes.** D-045's URL structure, D-046's
app/portal chooser, `templates/choose.html`, the service worker, the
manifest, and `static/js/*` in its entirety. All of it was correct for a
web product and all of it is moot for a native one.

## 7. The website, later

Rebuilt as a marketing page only: what the app does, screenshots, App
Store and Play badges, privacy policy, support contact. Static, no auth,
no database. A privacy policy URL and a support URL are **required** by
both stores, so this is not optional decoration — it is a submission
dependency, and the smallest version of it can ship before the app does.

> **Done 2026-12-26 — D-071.** `/support` and an app section in `/privacy`.
> The rebuilt website has to keep both addresses: they are in the store
> listings, and `/support#delete-account` is Google's account deletion link.

## 8. Effort

9 screens, ~2,200 lines of client logic, auth, camera, offline, push,
two store setups. Working steadily, **6–10 weeks**. N1–N3 produces
something real on a phone; N4–N6 is the long tail.

## 9. Division of labour

| Claude, from a cloud session | Adam |
|---|---|
| Scaffold Expo, write the screens, API client, tests | Developer accounts and payment |
| N1 backend work in this repo | App Store Connect listing, screenshots, review notes |
| Camera, push, offline, secure storage | Simulator testing on the Mac |
| Trigger EAS cloud builds | Final submission |

EAS Build compiles and signs iOS on Expo's machines, so a Mac is not
required to *build*. It is required to run the Simulator, which Adam
already uses.

## 10. The open question worth asking once

There are no users yet. Native is the right destination, but the risk to
this product is not the absence of an App Store listing — it is not
knowing whether students want it. The PWA can answer that now, for
nothing, and the answer should shape what N3 actually builds.

That is an argument about sequencing, not about the destination.
