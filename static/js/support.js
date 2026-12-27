/* AnalytIQ — the contact form on /support (D-071).
 *
 * Works signed out, because "I can't sign in" is the likeliest reason to be
 * here. That is why it does not reuse contact.js: that page redirects to
 * /login first, and its authFetch signs people out on a 401.
 *
 * The message goes to POST /api/contact, which stores it for the superadmin
 * dashboard. If a session exists its token goes along so the message can be
 * matched to the account; the endpoint ignores one that is missing or stale.
 */
(function () {
  'use strict';

  var form = document.getElementById('supportForm');
  var button = document.getElementById('supportSend');
  var status = document.getElementById('supportStatus');
  var name = document.getElementById('supportName');
  var email = document.getElementById('supportEmail');
  var topic = document.getElementById('supportTopic');
  var message = document.getElementById('supportMessage');

  function stored(key) {
    // Storage throws in some private modes; the form must work regardless.
    try { return localStorage.getItem(key); } catch (e) { return null; }
  }

  try {
    var user = JSON.parse(stored('currentUser') || 'null');
    if (user) {
      name.value = user.name || '';
      email.value = user.email || '';
    }
  } catch (e) { /* not JSON: leave the fields empty */ }

  // The stores link here for account deletion, so that answer must be showing,
  // not folded away under its question.
  function openLinkedAnswer() {
    var target = location.hash && document.getElementById(location.hash.slice(1));
    if (target && target.tagName === 'DETAILS') target.open = true;
  }
  window.addEventListener('hashchange', openLinkedAnswer);
  openLinkedAnswer();

  form.addEventListener('submit', async function (event) {
    event.preventDefault();

    var body = {
      name: name.value.trim(),
      email: email.value.trim(),
      subject: topic.value,
      message: message.value.trim()
    };
    if (!body.name || !body.message) {
      status.textContent = 'Please fill in every box.';
      return;
    }

    var headers = { 'Content-Type': 'application/json' };
    var token = stored('authToken');
    if (token) headers.Authorization = 'Bearer ' + token;

    button.disabled = true;
    status.textContent = 'Sending…';
    try {
      var resp = await fetch('/api/v1/contact', {
        method: 'POST',
        headers: headers,
        body: JSON.stringify(body)
      });
      if (!resp.ok) throw new Error('HTTP ' + resp.status);
      // Only the message is cleared, and only once the server has it.
      message.value = '';
      topic.value = '';
      status.textContent = 'Message sent. We\'ll reply to ' + body.email + '.';
    } catch (e) {
      status.textContent = 'Your message wasn\'t sent. Check your connection and try again.';
    } finally {
      button.disabled = false;
    }
  });
}());
