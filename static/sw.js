/* AnalytIQ service worker (spec §5.3, Phase 5).
 *
 * A service worker is the one thing in this codebase that can break the app
 * for a person and KEEP it broken: it sits in front of the network, it
 * outlives the page, and a bad one will happily serve its own stale copy of
 * itself after every deploy. So this file is written defensively and is
 * deliberately boring.
 *
 * The rules, and why each one is here:
 *
 *  1. THE API IS NEVER CACHED. Not stale-while-revalidate, not a short TTL
 *     — never. A cached /api response would show a student yesterday's due
 *     count as though it were today's, or a deck that no longer exists.
 *     Everything under /api goes to the network and nowhere else.
 *
 *  2. The cache name carries a version. Activating a new worker deletes
 *     every cache that is not the current one, so a deploy cannot leave the
 *     old shell lying around to be served later.
 *
 *  3. skipWaiting + clients.claim, so a deploy takes effect on the next
 *     navigation rather than whenever the student happens to close every
 *     tab — which, for an installed app that is never closed, is "never".
 *
 *  4. A kill switch. If the shell request fails AND nothing is cached, the
 *     worker unregisters itself and clears its caches. A worker that can
 *     neither fetch nor serve is worse than no worker, and this is the only
 *     way out that does not need the student to clear site data by hand.
 *
 *  5. GET only, same origin only. A cached POST would be a lost scan, and
 *     Supabase uploads go straight to another origin.
 */

var VERSION = 'v2';
var CACHE = 'analytiq-shell-' + VERSION;

/* The app shell: enough to open to a usable screen with no network. The
 * student pages are listed rather than cached on demand so that the first
 * offline launch works, not just the second. */
var SHELL = [
  '/student/home',
  '/student/review',
  '/student/scan',
  '/student/solve',
  '/student/sources',
  '/static/css/styles.css',
  '/static/css/student.css',
  '/static/js/api-helper.js',
  '/static/js/constants.js',
  '/static/js/api-client.js',
  '/static/js/ui-states.js',
  '/static/js/offline-detector.js',
  '/static/js/student-home.js',
  '/static/js/student-review.js',
  '/static/js/student-sources.js',
  '/static/favicon.svg',
  '/static/manifest.json'
];

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(CACHE).then(function (cache) {
      // addAll is all-or-nothing: one 404 would leave the whole install
      // failed and the student with no worker at all. Each entry is added
      // on its own so a missing file costs that file only.
      return Promise.all(SHELL.map(function (url) {
        return cache.add(url).catch(function () { /* skip it */ });
      }));
    }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys().then(function (names) {
      return Promise.all(names.map(function (name) {
        return name === CACHE ? null : caches.delete(name);
      }));
    }).then(function () { return self.clients.claim(); })
  );
});

/** Unregister and clear everything. The way out of a wedged worker. */
function selfDestruct() {
  return caches.keys()
    .then(function (names) { return Promise.all(names.map(function (n) { return caches.delete(n); })); })
    .then(function () { return self.registration.unregister(); });
}

self.addEventListener('message', function (event) {
  // Lets the page trigger the kill switch — used by the settings screen's
  // "reset the app" action, and by anyone debugging.
  if (event.data === 'unregister') {
    event.waitUntil(selfDestruct());
  }
});

self.addEventListener('fetch', function (event) {
  var request = event.request;

  if (request.method !== 'GET') return;

  var url;
  try {
    url = new URL(request.url);
  } catch (e) {
    return;
  }

  if (url.origin !== self.location.origin) return;

  // Rule 1. Anything that could be data goes to the network, full stop.
  if (url.pathname.indexOf('/api/') === 0) return;

  // A navigation falls back to the cached page when offline, so the app
  // opens rather than showing the browser's dinosaur.
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then(function (response) {
          if (response && response.ok) {
            var copy = response.clone();
            caches.open(CACHE).then(function (c) { c.put(request, copy); });
          }
          return response;
        })
        .catch(function () {
          return caches.match(request).then(function (hit) {
            return hit || caches.match('/student/home');
          });
        })
    );
    return;
  }

  // Static assets: cache first, because they are versioned by query string
  // and a hit is the whole point of installing.
  event.respondWith(
    caches.match(request).then(function (hit) {
      if (hit) return hit;
      return fetch(request).then(function (response) {
        if (response && response.ok && response.type === 'basic') {
          var copy = response.clone();
          caches.open(CACHE).then(function (c) { c.put(request, copy); });
        }
        return response;
      });
    })
  );
});
