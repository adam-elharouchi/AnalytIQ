# AnalytIQ native app — design system

**Status:** agreed (D-056) · **Written:** 2026-11-27
**Mockup:** [`docs/design/app_mockup.html`](design/app_mockup.html) (open it in a browser)

This is the brand and UI system the Expo app (N2 onward) is built from.
It is extracted from what the website already does, not invented: the
palette, the dark navy surfaces and the floating IDE windows on the
home page all come from `static/css/styles.css` and
`static/js/hero-bg-animation.js`.

---

## 1. What the website does today

| | Website hero (`templates/index.html`) | Student PWA (`templates/student/*`) |
|---|---|---|
| Background | `#111827` navy with five frosted "IDE windows" floating slowly, code typing into them | flat `#111827` |
| Signature | the window: three traffic-light dots, a mono filename, frosted glass, soft drift | none |
| Personality | technical, confident, a little playful | plain, functional |

The student app carries the colours but none of the personality. The
native app should carry both.

**One accessibility bug found in the existing palette:** brand blue
`#2569f4` used as *text* is 3.7:1 on the page background and 3.3:1 on
surfaces — below the 4.5:1 that small text needs. It shows up as the
active tab label and the "IQ" of the wordmark at small sizes. Blue
*fills* with white text are fine (4.8:1). The fix is a lighter text-only
shade, `#5b8cff` (5.0–5.6:1), below.

## 2. Brand core

- **Positioning.** For students who learn from slides and lecture notes,
  AnalytIQ turns a photo of the page into flashcards and worked
  solutions, each traced back to the page it came from — unlike generic
  flashcard apps that make you type everything, or AI chat that makes
  things up.
- **Promise.** Every card and every answer shows where it came from.
- **Personality.** Precise, not cold · Clever, not showy · Calm, not
  sleepy.
- **Sliders.** Modern (8/10) · Serious 6, Playful 4 · Accessible over
  premium · Minimal with one expressive moment · Technical leaning.
- **Primary action.** On first open: sign in. After that: start today's
  review.
- **Proof points.** Source quotes located in the student's own text;
  numeric answers computed by SymPy, not by the model (both are real —
  see `CLAUDE.md`). No invented usage numbers until there are users.

## 3. The signature element: the window

On the website the windows are decoration around a data-analytics
product. In the app they become the **container for the student's own
material**:

- A **flashcard is a window.** Its title bar shows the source in mono —
  `lecture_04.pdf · p.12` — so "traced back to the page" is visible on
  every card, not buried in a detail screen.
- A **solve result is a window** titled `solve.py`, with a green
  `✓ verified` when SymPy computed the answer.
- The **home "due today" card is a window** titled `due_today`.
- The **welcome screen** keeps the floating, drifting windows from the
  website — rewritten with student content (a slide formula, a verified
  solve, a card being typed) instead of pandas code — with the wordmark
  centred above it and the **sign-in form itself inside a `sign_in`
  window** (Adam's pick, D-056). The form window stays still; only the
  dimmed background windows drift, because a moving text field is hard
  to tap.

Everything else (lists, settings, forms) is plain surfaces. The window
appears where the product's promise is, and nowhere else: that keeps it
a signature rather than wallpaper.

## 4. Voice

1. **Plain verbs.** "Start review", "Scan new pages", "Email me a sign-in
   link". Not "Begin your learning journey".
2. **Say where things came from.** "From your slide", "Computed, not
   guessed". This is the product's promise in microcopy.
3. **Errors say what to do.** "That photo was too blurry to read. Try
   again with the page flat and well lit." Never "Something went wrong".

Tagline: **Study what you were actually taught.**

## 5. Tokens

Dark is the brand — the website is dark-only and the windows only read
on navy. Launch dark-only; a light theme is a later decision.

```ts
// app/src/theme/tokens.ts — the only place a raw value may appear
export const color = {
  bg: '#111827',          // page
  surface: '#1a2235',     // lists, inputs, tab bar
  card: '#1f283a',        // solid card
  windowGlass: 'rgba(34,44,62,0.72)',   // the signature, over blur
  windowBar: 'rgba(100,116,139,0.28)',
  border: 'rgba(255,255,255,0.10)',
  borderStrong: 'rgba(226,232,240,0.18)',
  text: '#f0f4ff',        // 16.1:1 on bg
  text2: '#929baf',       // 6.0:1 on bg, 5.7:1 on surface
  brand: '#2569f4',       // fills only: buttons, progress, focus ring
  brandPressed: '#1d5ad4',
  brandText: '#5b8cff',   // brand as text/icon: 5.6:1 bg, 5.0:1 surface
  brandTint: 'rgba(37,105,244,0.14)',
  success: '#10b981',     // 7.0:1
  warning: '#f59e0b',     // 8.3:1
  danger: '#f87171',      // 6.4:1 (the site's #ef4444 is 4.7, too tight)
  dotRed: '#ef4444', dotYellow: '#f59e0b', dotGreen: '#10b981',
} as const;

export const font = {
  body: 'System',         // SF Pro on iOS, Roboto on Android
  mono: 'Menlo',          // iOS; 'monospace' on Android. Window titles, formulas
} as const;

export const size = { xs: 12, sm: 14, base: 16, lg: 18, xl: 21, '2xl': 28, '3xl': 34, display: 44 } as const;
export const weight = { regular: '400', semibold: '600', heavy: '800' } as const;
export const space = { 1: 4, 2: 8, 3: 12, 4: 16, 5: 20, 6: 24, 8: 32, 12: 48 } as const;
export const radius = { sm: 6, md: 10, lg: 14, xl: 20, pill: 999 } as const;
export const elevation = {
  window: { shadowColor: '#000', shadowOpacity: 0.45, shadowRadius: 16, shadowOffset: { width: 0, height: 8 }, elevation: 8 },
} as const;
export const motion = {
  fast: 180, base: 300,
  float: { amplitude: 14, durationsMs: [14000, 17000, 20000] }, // welcome screen only
} as const;
```

Same family as the website's values (`--radius-md` 0.5rem → 10, spacing
on a 4px base), nudged up slightly because a thumb is bigger than a
cursor.

## 6. Components

- **Buttons.** 52pt tall. Primary: brand fill, white text, one per
  screen. Secondary: outline in `borderStrong`. Pressed state darkens to
  `brandPressed`; disabled is 50% opacity. Haptic tick on press.
- **Inputs.** Visible label above (never placeholder-only), 50pt,
  focus = brand border + `brandTint` ring.
- **Tab bar.** Home · Scan · Solve · Decks, as today. Outline icons at
  1.8 stroke, one set (Lucide via `lucide-react-native`). Active =
  `brandText`. Frosted surface (`expo-blur`). Settings stays in the
  header, as the PWA does (four tabs is the comfortable limit).
- **Window.** `<Window title="lecture_04.pdf · p.12">` — `expo-blur`
  BlurView, three dots, mono title, `radius.lg`, `elevation.window`.
- **Review ratings.** Again / Hard / Good / Easy, each tinted
  danger / warning / success / brandText, with the next interval under
  it. The word is always shown, so colour is never the only signal.
  They sit directly under the card, not pinned to the bottom of the
  screen.
- **Ask about this card.** Under the ratings, a window with the round
  blue "IQ" badge. It is the chat from the website's Practice
  Playground (the "Code Assistant" popup), rebuilt as a tutor scoped to
  the card on screen. The student's messages are blue bubbles on the
  right; replies are surface bubbles on the left. The input is a pill
  with a round send button. Every reply ends with a link back to the
  source page it drew on (`↳ p.12, "…"`), in keeping with the rule that
  the trusted field is constructed, not claimed: the quote is located
  in the student's own text, as in Phase 3.
  **This needs backend work that does not exist yet.** The student API
  has no chat route; the playground's assistant belongs to the professor
  platform. It is a new AI endpoint, with its own per-account rate limit
  and a daily cap like `/solve`. It belongs in N3 with the review
  screen, not N2.
- **States.** Every screen ships loading (skeleton windows), empty
  ("No cards due. Scan a page to make some."), offline and error states.

## 7. Motion

- The floating windows run **only on the welcome/sign-in screen**, with
  `react-native-reanimated`, 14–20 s drifts, ±14pt, as on the website.
- Card flip and screen transitions: 180–300 ms, one easing curve.
- Respect the OS **Reduce Motion** setting: windows sit still, the
  typing cursor stops blinking.

## 8. Where this lands in the plan

| Phase | Design work |
|---|---|
| **N2** | tokens file, `Window`, `Button`, `TextField`, tab bar, the animated welcome/sign-in screen, app icon and splash |
| **N3** | review screen (card as window, with "Ask about this card"), scan flow, home |
| **N4** | solve (`solve.py` window), practice, decks, settings |

## 9. Quality check

- [x] Every colour pair in use passes WCAG AA (numbers in §5)
- [x] One signature element, used where the promise is
- [x] Colour never the only signal (ratings carry words)
- [x] Reduce Motion respected; tap targets ≥ 44pt (52pt buttons, 56pt tabs)
- [x] Two families at most (system + mono), three weights
- [ ] App icon — needs a decision: the "IQ" monogram in white on brand
      blue is the obvious candidate, matching `static/favicon.svg`
- [ ] Copy in the mockup (names, card counts) is illustrative, not real data
