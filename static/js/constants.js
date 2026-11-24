/**
 * constants.js — centralised magic values (Task 15)
 *
 * Import order: load before other JS modules so they can reference APP_CONSTANTS.
 */
window.APP_CONSTANTS = {
    // Auth
    AUTH_TOKEN_KEY:   'authToken',
    USER_STORAGE_KEY: 'currentUser',

    // API
    DEFAULT_PAGE_SIZE: 10,
    MAX_PAGE_SIZE:     100,

    // UI
    DEBOUNCE_MS:      500,
    TOAST_DURATION_MS: 3000,
    CACHE_TTL_MS:     300000, // 5 min — matches apiCache.TTL in api-helper.js

    // Exercise difficulty colours (mirrors getDifficultyColor in api-helper.js)
    DIFFICULTY_COLORS: {
        easy:   '#10b981',
        medium: '#2569f4',
        hard:   '#ef4444',
    },

    // File upload limits (mirrors config.py)
    MAX_PDF_SIZE_MB: 50,
    ALLOWED_EXTENSIONS: ['pdf'],
};

/* ------------------------------------------------------------ surfaces
 *
 * There are two products behind one sign-in: the student app at "/" and
 * the professor platform at "/professor" (D-045).
 *
 * A student account has only one of them, so there is nothing to ask.
 * Everyone else has both, and which they want is not something their role
 * can answer — Adam is a professor account who wants the student app on
 * his phone and the platform on his laptop. So a dual-access account is
 * asked once per device and the answer is remembered (D-046).
 *
 * Per device, in localStorage, rather than on the user record: the same
 * person genuinely wants different answers on a phone and a laptop, and
 * it needs no migration.
 *
 * These live in constants.js, which is not where functions usually go,
 * because it is the one file BOTH shells load — templates/base.html for
 * the professor platform, templates/student/_base.html for the app, and
 * signin-link.html standalone. auth.js is loaded by 18 templates but not
 * by the student app, so putting them there would have meant either
 * duplicating the key or pulling professor auth into the student shell.
 */
var SURFACE_KEY = 'analytiq.surface';
var SURFACE_APP = 'app';
var SURFACE_PORTAL = 'portal';

/** Home of a surface, or null for an unknown value — a corrupt or
 *  hand-edited key should fall through to asking, not to a blank page. */
function homeForSurface(surface) {
  if (surface === SURFACE_APP) return '/';
  if (surface === SURFACE_PORTAL) return '/professor';
  return null;
}

/** True when this account has only the student app and nothing to choose. */
function isStudentOnly() {
  try {
    var stored = JSON.parse(localStorage.getItem('currentUser') || '{}');
    return stored.role === 'student';
  } catch (e) {
    return false;
  }
}

/** Remember which product this device goes to, and stop asking. */
function rememberSurface(surface) {
  try {
    localStorage.setItem(SURFACE_KEY, surface);
  } catch (e) {
    // Private mode or full storage. The choice still applies to this
    // navigation; the person is just asked again next time, which beats
    // refusing to move.
  }
}

function storedSurface() {
  try {
    return localStorage.getItem(SURFACE_KEY);
  } catch (e) {
    return null;
  }
}
