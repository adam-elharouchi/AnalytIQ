# AnalytIQ — App Store and Google Play submission pack (N6, D-070)

Drafted by Claude on 2026-11-29 for Adam to review, change and paste in.
**Nothing here is published.** The privacy policy text in §6 is a draft for
Adam's sign-off, and ideally a lawyer's, before it goes on the website.

Things marked **CONFIRM** are facts only Adam can check.

---

## 1. What only Adam can do

- [ ] Apple Developer Program, $99 a year. Use the account that will own
      the app; transferring an app later is slow.
- [ ] Google Play Console, $25 once.
- [ ] Expo account, then `eas init` in `AnalytIQ-App`. That writes the
      project id into `app.json`, and EAS Build can then compile and sign in
      the cloud. Build numbers are already set to count up automatically
      (`eas.json`).
- [ ] Create the app in App Store Connect: bundle id `com.myanalytiq.app`
      and SKU `analytiq-ios`. On Google Play the package is the same,
      `com.myanalytiq.app`.
- [ ] Create the reviewer account (§5).
- [ ] Approve and publish the privacy policy (§6). Apple checks that the
      policy linked from the listing matches what the app does.
- [ ] **Before December:** a `.com` sender in Resend and
      `MAIL_DEFAULT_SENDER` on Render. Otherwise magic-link sign-in stops
      when the `.org` domain lapses. The reviewer account uses a password,
      so review itself doesn't depend on it.

## 2. Store listing (Apple and Google)

**Name:** AnalytIQ
**Subtitle** (Apple, max 30 characters): Flashcards from your notes
**Short description** (Google, max 80): Photograph your notes. Get flashcards, practice questions and checked maths.

**Promotional text** (Apple, max 170; can change without a review):
Photograph a page of slides or notes and get flashcards and practice
questions, each one traced back to the sentence it came from.

**Description:**

> Turn the pages you already have into study material you can trust.
>
> **Scan.** Photograph slides, handouts or notes. AnalytIQ reads every page,
> and you can correct anything it misread before going on.
>
> **Cards and questions that point back to your page.** Every flashcard and
> practice question carries the sentence it came from. Anything that can't
> be traced to your page is dropped, and AnalytIQ tells you how many were.
>
> **Review at the right time.** Spaced repetition brings each card back just
> before you'd forget it. Optional reminders tell you when cards are due,
> and reviewing works offline.
>
> **Practice with honest marking.** Multiple-choice and numeric answers are
> checked exactly. Short answers earn a point only where your own words show
> it, and you see which words counted.
>
> **Solve, step by step.** Photograph a maths problem. Every step is worked
> through a maths engine and labelled checked or not checked, and the answer
> shown is the computed one, not a guess.
>
> **Ask about a card.** Not sure why an answer is right? Ask, and the reply
> quotes your page when it can.

**Keywords** (Apple, max 100 characters, comma-separated, no spaces needed):
`flashcards,study,notes,spaced repetition,exam,revision,practice,quiz,maths,homework`

**Category:** Education (primary), Productivity (secondary).
**Age rating:** 4+. The questionnaire answers are all "None"; there is no
user-to-user content.
**Support URL:** https://myanalytiq.com
**Privacy policy URL:** https://myanalytiq.com/privacy (after §6 is published)

## 3. Apple's privacy questions ("App Privacy" in App Store Connect)

**Does the app collect data?** Yes.
**Is any data used for tracking?** No. There are no ads, no third-party
analytics SDK in the app, and no data broker.

| Data type (Apple's name) | Collected | Linked to the user | Purpose |
|---|---|---|---|
| Contact Info → Email Address | Yes | Yes | App Functionality (sign-in, account email) |
| Contact Info → Name | Yes | Yes | App Functionality |
| User Content → Photos or Videos | Yes (page photos the student takes) | Yes | App Functionality |
| User Content → Other User Content (cards, answers, questions, corrected text, solutions) | Yes | Yes | App Functionality |
| Diagnostics → Crash Data / Other Diagnostic Data | **CONFIRM** | — | — |

**CONFIRM, diagnostics:** the server reports errors to Sentry when
`SENTRY_DSN` is set on Render. If it is set, declare "Other Diagnostic Data:
collected, not linked to the user (if user ids are scrubbed) or linked (if
not), purpose App Functionality". The app itself has no crash reporter.

This matches the privacy manifest built into the app (`ios.privacyManifests`
in `app.json`): email, name, photos and other user content, all for app
functionality, none for tracking.

## 4. Google Play data safety form

- **Data collected:** email address, name (Personal info); photos (Photos
  and videos); other user-generated content (App activity → "Other
  user-generated content").
- **Shared with third parties:** Google's Gemini API processes page photos
  and text to read pages and make cards. Under Google's form this is a
  service provider processing on our behalf, which Google does not count as
  "sharing".
- **Encrypted in transit:** yes (HTTPS only).
- **Users can request deletion:** yes, in the app (Settings → Delete
  account), and it is immediate.
- **Required or optional:** email and name are required. Photos are optional
  (only if the student scans).

**CONFIRM, Gemini terms:** Google's paid API tier does not use prompts or
files to improve its models; the free tier may. The production key should be
on a paid (billed) project. The 402 "prepayment credits" error in November
suggests it is.

## 5. Notes for the reviewers

**Create the account** (password from the environment, never typed into a
file):

```bash
REVIEW_EMAIL=appreview@myanalytiq.com REVIEW_PASSWORD='…' python scripts/create_review_account.py
```

It refuses an email that already exists. It creates one ready deck,
"Sample: Net Present Value", with 4 cards and 2 practice questions, all made
from fixed text, so nothing calls the AI.

**Review notes to paste:**

> Sign in with the email and password below. The account has a sample deck
> ready under Decks → "Sample: Net Present Value".
>
> - **Review:** Home → Start review. Tap a card to see the answer, then rate it.
> - **Practice:** open the deck → Practise 2 questions.
> - **Scan:** the Scan tab photographs pages (the camera needs a real device;
>   "From photos" works on any device). Reading takes up to a minute.
> - **Solve:** the Solve tab, one photo of a maths problem.
> - **Reminders:** Settings → Review reminders (local notifications).
> - **Delete account:** Settings → Delete account. It asks for the password
>   and deletes everything at once.
>
> The app has no in-app purchases and no third-party sign-in.

## 6. Privacy policy — draft additions for the student app

The current policy (updated 2026-02-20) was written for the professor
platform. Suggested new section, for Adam's wording and sign-off:

> **The AnalytIQ app (iPhone and Android)**
>
> *What you give us.* Your name, email address and password (stored only as
> a hash). The photos of pages you choose to scan, the text read from them
> and any corrections you make. The cards, practice questions, answers,
> questions about cards and solutions created from them, and your review
> history.
>
> *How it is processed.* Page photos and text are sent to Google's Gemini
> API to read the page, make cards and questions, mark short answers and
> work out problems. Google processes this on our behalf and does not use it
> to train its models. Files are stored with Supabase, and the service runs
> on Render.
>
> *On your phone.* The app keeps a copy of your review queue and decks so
> they work offline, and schedules review reminders on the phone itself. Your
> study schedule is not sent to Apple or Google to deliver these reminders.
>
> *What we do not do.* No advertising, no tracking across apps or websites,
> no sale of personal information.
>
> *Deleting your data.* Settings → Delete account removes your account, your
> photos and everything made from them, immediately and permanently. Signing
> out removes the copies kept on your phone.
