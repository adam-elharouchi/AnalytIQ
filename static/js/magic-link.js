/* AnalytIQ — "email me a sign-in link" on the login page (D-003).
 *
 * Two behaviours worth stating, because both are deliberate:
 *
 *  - The button is hidden unless the deployment can send email. A button
 *    that accepts a click and sends nothing is indistinguishable from a lost
 *    message, and the student waits for an email that was never attempted.
 *
 *  - The confirmation never says whether the address has an account. The
 *    endpoint is careful about that — a different answer for a known address
 *    turns the form into a test for which of your users exist — and it would
 *    be undone here by a friendlier message.
 */
(function () {
  'use strict';

  var section, button, message, emailInput;

  function say(text) {
    message.textContent = text;
    message.style.display = 'block';
  }

  async function emailEnabled() {
    try {
      var resp = await fetch('/api/v1/auth/signin-methods');
      if (!resp.ok) return false;
      var body = await resp.json();
      return body.magic_link === true;
    } catch (e) {
      return false;
    }
  }

  async function request() {
    var email = (emailInput && emailInput.value || '').trim();
    if (!email) {
      say('Type your email address first.');
      return;
    }

    button.disabled = true;
    var original = button.textContent;
    button.textContent = 'Sending…';

    try {
      var resp = await fetch('/api/v1/auth/magic-link', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email })
      });
      var body = {};
      try { body = await resp.json(); } catch (e) { /* empty body */ }

      if (resp.ok) {
        say(body.message || 'If that address has an account, a sign-in link is on its way.');
        button.textContent = 'Link sent';
        return;  // stays disabled: a second link invalidates nothing, but
                 // two links in an inbox is a worse experience than one
      }
      say(body.error || 'Could not send a link just now.');
    } catch (e) {
      say('Could not reach the server. Check your connection.');
    }
    button.disabled = false;
    button.textContent = original;
  }

  document.addEventListener('DOMContentLoaded', async function () {
    section = document.getElementById('magicLinkSection');
    button = document.getElementById('magicLinkButton');
    message = document.getElementById('magicLinkMessage');
    emailInput = document.getElementById('signinEmail');
    if (!section || !button) return;

    if (!(await emailEnabled())) return;

    section.style.display = 'block';
    button.addEventListener('click', request);
  });
})();
