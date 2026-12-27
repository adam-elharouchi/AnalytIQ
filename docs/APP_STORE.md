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
- [ ] Read and approve the privacy policy (§6), now written into
      `templates/privacy.html`. Merging publishes it. Apple checks that the
      policy linked from the listing matches what the app does.
- [ ] Decide the minimum age (§6). The policy says 18 and over; the listing
      says 4+.
- [ ] Choose a contact address that receives mail and set `SUPPORT_EMAIL` on
      Render. `/support` and the privacy policy then show it. Until then the
      contact form is the only way in. Its messages appear in the superadmin
      dashboard under Support, and nothing emails you, so check there.
- [ ] **Before 5 January 2027,** when the `.org` registration expires: a
      `.com` sender in Resend and `MAIL_DEFAULT_SENDER` on Render. Otherwise
      magic-link sign-in and password resets stop. The reviewer account uses
      a password, so review itself doesn't depend on it.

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
> **Scan.** Photograph slides, handouts or notes, or add a PDF. AnalytIQ reads every page,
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
**Support URL:** https://myanalytiq.com/support
**Privacy policy URL:** https://myanalytiq.com/privacy
(Both go live when D-071 is merged and deployed.)

## 3. Apple's privacy questions ("App Privacy" in App Store Connect)

**Does the app collect data?** Yes.
**Is any data used for tracking?** No. There are no ads, no third-party
analytics SDK in the app, and no data broker.

| Data type (Apple's name) | Collected | Linked to the user | Purpose |
|---|---|---|---|
| Contact Info → Email Address | Yes | Yes | App Functionality (sign-in, account email) |
| Contact Info → Name | Yes | Yes | App Functionality |
| User Content → Photos or Videos | Yes (page photos the student takes) | Yes | App Functionality |
| User Content → Other User Content (PDFs the student adds, cards, answers, questions, corrected text, solutions) | Yes | Yes | App Functionality |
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
  and videos); PDFs the student adds (Files and docs); other user-generated content (App activity → "Other
  user-generated content").
- **Shared with third parties:** Google's Gemini API processes page photos,
  PDFs and text to read pages and make cards. Under Google's form this is a
  service provider processing on our behalf, which Google does not count as
  "sharing".
- **Encrypted in transit:** yes (HTTPS only).
- **Users can request deletion:** yes, in the app (Settings → Delete
  account), and it is immediate.
- **Account deletion URL** (Google asks for one that works without the
  app): https://myanalytiq.com/support#delete-account
- **Required or optional:** email and name are required. Photos and
  files are optional (only if the student scans).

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
>   "From photos" and "PDF" work on any device). Reading takes up to a minute.
> - **Solve:** the Solve tab, one photo of a maths problem.
> - **Reminders:** Settings → Review reminders (local notifications).
> - **Delete account:** Settings → Delete account. It asks for the password
>   and deletes everything at once.
>
> The app has no in-app purchases and no third-party sign-in.

## 6. Privacy policy

The app section is written into `templates/privacy.html` ("The AnalytIQ App"),
ahead of the numbered sections, which still cover the professor platform. The
page is the only copy, so this file can't drift from it. **For Adam's
sign-off, and ideally a lawyer's, before merging.**

Each statement was checked against the code. Two things need Adam:

- **CONFIRM, training.** The policy does not say whether Google trains on
  students' pages. That depends on the Gemini key being on a paid project
  (§4). Once confirmed, add to "How it is processed": "Google does not use it
  to train its models." `test_it_does_not_yet_promise_what_google_does_with_pages`
  guards this and should be removed at the same time.
- **CONFIRM, age.** Section 11 says the Service is not for anyone under 18.
  §2 rates the app 4+ and the app is for students, some of whom are 16 or 17.
  Lowering the age brings children's privacy law into it, so it is not a
  wording fix.
