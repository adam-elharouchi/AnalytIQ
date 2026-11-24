/* AnalytIQ Mobile — install and update handling (spec §5.3, Phase 5).
 *
 * Registers the service worker and deals with the two things people
 * actually notice about an installed web app:
 *
 *  - being able to install it at all, which needs the browser's own prompt
 *    to be captured and re-offered at a sensible moment rather than fired
 *    the instant the page loads;
 *  - being stuck on an old version, which is what a service worker causes
 *    if an update is never surfaced. When a new worker takes over, the page
 *    says so and offers a reload instead of silently diverging from the
 *    server.
 *
 * Registration is skipped off a secure context, because a service worker
 * is not available there and the console error is noise.
 */
(function () {
  'use strict';

  var deferredPrompt = null;

  function banner(text, actionLabel, onAction) {
    var bar = document.createElement('div');
    bar.className = 'stu-appbar';
    bar.setAttribute('role', 'status');

    var label = document.createElement('span');
    label.textContent = text;
    bar.appendChild(label);

    var button = document.createElement('button');
    button.className = 'stu-btn stu-btn--primary stu-appbar__action';
    button.textContent = actionLabel;
    button.addEventListener('click', function () {
      bar.remove();
      onAction();
    });
    bar.appendChild(button);

    var dismiss = document.createElement('button');
    dismiss.className = 'stu-appbar__dismiss';
    dismiss.setAttribute('aria-label', 'Dismiss');
    dismiss.textContent = '×';
    dismiss.addEventListener('click', function () { bar.remove(); });
    bar.appendChild(dismiss);

    document.body.appendChild(bar);
    return bar;
  }

  function register() {
    if (!('serviceWorker' in navigator) || !window.isSecureContext) return;

    navigator.serviceWorker.register('/sw.js').then(function (reg) {
      reg.addEventListener('updatefound', function () {
        var incoming = reg.installing;
        if (!incoming) return;
        incoming.addEventListener('statechange', function () {
          // An installed worker with a controller already present means an
          // update is waiting, not a first install.
          if (incoming.state === 'installed' && navigator.serviceWorker.controller) {
            banner('A new version is ready.', 'Reload', function () {
              window.location.reload();
            });
          }
        });
      });
    }).catch(function () {
      // A failed registration costs offline support and nothing else; the
      // app works without it, so this is not worth shouting about.
    });
  }

  /** The kill switch, reachable from the settings screen. */
  window.analytiqResetApp = function () {
    if (!('serviceWorker' in navigator)) return Promise.resolve();
    return navigator.serviceWorker.getRegistration().then(function (reg) {
      if (reg && reg.active) reg.active.postMessage('unregister');
      return reg ? reg.unregister() : null;
    }).catch(function () { /* nothing more we can do */ });
  };

  window.addEventListener('beforeinstallprompt', function (event) {
    // Chrome fires this instead of showing its own prompt. Holding it lets
    // the settings screen offer "Add to home screen" where someone is
    // actually looking for it.
    event.preventDefault();
    deferredPrompt = event;
    window.dispatchEvent(new CustomEvent('analytiq:installable'));
  });

  /** iOS, including iPadOS 13+ which reports itself as a Mac. */
  function isIOS() {
    var ua = navigator.userAgent || '';
    if (/iphone|ipad|ipod/i.test(ua)) return true;
    // iPadOS 13+ sends a desktop Safari UA; touch points give it away.
    return /macintosh/i.test(ua) && navigator.maxTouchPoints > 1;
  }

  /** Already running from the home screen? */
  function isStandalone() {
    if (window.navigator.standalone === true) return true;  // iOS
    try {
      return window.matchMedia('(display-mode: standalone)').matches;
    } catch (e) {
      return false;
    }
  }

  window.analytiqIsIOS = isIOS;
  window.analytiqIsStandalone = isStandalone;

  /** Can we offer a one-tap install?
   *
   *  Only Chromium fires beforeinstallprompt. Safari has never implemented
   *  it and does not intend to — on iOS the install is Share → Add to Home
   *  Screen, done by hand. Treating "no prompt" as "cannot install" is what
   *  made the install card invisible on every iPhone, which is most of the
   *  audience for a student phone app.
   */
  window.analytiqCanInstall = function () { return deferredPrompt !== null; };

  /** Should we *tell* them how to install, even without a prompt? */
  window.analytiqShouldExplainInstall = function () {
    return isIOS() && !isStandalone();
  };

  window.analytiqInstall = function () {
    if (!deferredPrompt) return Promise.resolve(false);
    var prompt = deferredPrompt;
    deferredPrompt = null;
    prompt.prompt();
    return prompt.userChoice.then(function (choice) {
      return choice && choice.outcome === 'accepted';
    });
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', register);
  } else {
    register();
  }
})();
