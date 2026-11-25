/* AnalytIQ — exchange a magic link for a session (spec §6, D-003).
 *
 * The link arrives as /signin-link?token=… from an email. This page trades
 * the token for the same JWT a password sign-in produces and then sends the
 * student where they belong.
 *
 * The token is removed from the address bar before anything else happens.
 * It is single-use so a stale copy is harmless, but a URL lingers in
 * history, in a shared screen, and in whatever the next page sends as a
 * Referer — and none of those are places a credential should sit even
 * briefly.
 */
(function () {
  'use strict';

  function show(title, detail, showRetry) {
    document.getElementById('link-status').textContent = title;
    document.getElementById('link-detail').textContent = detail;
    document.getElementById('link-retry').hidden = !showRetry;
  }

  async function run() {
    var params = new URLSearchParams(window.location.search);
    var token = params.get('token');

    // Strip it immediately, before any await.
    if (token && window.history && window.history.replaceState) {
      window.history.replaceState({}, document.title, window.location.pathname);
    }

    if (!token) {
      show('That link is incomplete',
           'It has no sign-in token in it. Ask for a new one.', true);
      return;
    }

    try {
      var resp = await fetch('/api/v1/auth/magic-link/consume', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token: token })
      });
      var body = {};
      try { body = await resp.json(); } catch (e) { /* empty body */ }

      if (!resp.ok) {
        show('That link did not work',
             body.error || 'Ask for a new sign-in link.', true);
        return;
      }

      // Stored exactly as AuthManager.signIn stores it, through the same
      // methods. The user object carries BOTH `id` and `user_id`: signIn
      // writes both and comments that existing code depends on it, so a
      // hand-rolled object here with only one of them would sign the
      // student in and then break something later, somewhere else.
      var user = {
        id: body.user_id,
        user_id: body.user_id,
        name: body.name,
        email: body.email,
        role: body.role || 'student'
      };

      // `authManager` is declared with const at the top level of auth.js,
      // which creates a script-scope binding and NOT a property of window —
      // so `window.authManager` is undefined and a check on it would always
      // take the fallback. Referenced by bare name with a typeof guard.
      if (typeof authManager !== 'undefined' && authManager) {
        authManager.saveToken(body.token);
        authManager.saveRefreshToken(body.refresh_token);
        authManager.saveUser(user);
      } else {
        localStorage.setItem('authToken', body.token);
        if (body.refresh_token) localStorage.setItem('refreshToken', body.refresh_token);
        localStorage.setItem('currentUser', JSON.stringify(user));
      }

      show('Signed in', 'Taking you to your cards…', false);
      // One routing rule, not two. This used to carry its own copy of the
      // role check, which is how the two sign-in paths could disagree.
      window.location.href = homeForCurrentUser();
    } catch (e) {
      show('Something went wrong', 'Check your connection and ask for a new link.', true);
    }
  }

  document.addEventListener('DOMContentLoaded', run);
})();
