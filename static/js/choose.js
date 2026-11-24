/* AnalytIQ — the fork in the road (D-046).
 *
 * Shown to an account that has both products. Records which one this
 * device goes to, then goes there. The preference lives in localStorage
 * under `analytiq.surface`; auth.js owns the key and the helpers, and
 * this file is only the screen.
 *
 * Two cases this has to get right, because both strand someone:
 *
 *   - A student should never see this page. They have one product, so
 *     there is nothing to ask, and asking implies an option they do not
 *     have. They are sent straight to the app.
 *
 *   - Someone who is not signed in should not see it either. Choosing a
 *     destination before you have an account is a question about nothing,
 *     and both destinations would bounce them to sign-in anyway.
 */
(function () {
  'use strict';

  function isSignedIn() {
    try {
      return !!localStorage.getItem('authToken');
    } catch (e) {
      return false;  // storage blocked: treat as signed out
    }
  }

  function go(surface) {
    // Order matters: record first, then navigate. If the write throws
    // (private mode, full storage) rememberSurface swallows it and the
    // navigation still happens — the person gets where they asked to go
    // and is simply asked again next time.
    rememberSurface(surface);
    window.location.href = homeForSurface(surface) || '/';
  }

  document.addEventListener('DOMContentLoaded', function () {
    if (!isSignedIn()) {
      window.location.replace('/login');
      return;
    }
    if (isStudentOnly()) {
      window.location.replace('/');
      return;
    }

    var cards = document.querySelectorAll('.choose-card[data-surface]');
    Array.prototype.forEach.call(cards, function (card) {
      card.addEventListener('click', function () {
        go(card.dataset.surface);
      });
    });
  });
})();
