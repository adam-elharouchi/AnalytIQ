/* AnalytIQ Mobile — settings (Phase 5, gap audit G-15).
 *
 * Profile and courses have had working, tested APIs since Phase 1 and no
 * screen at all, which meant `student_sources.course_id` could never be
 * set and every scan was uncategorised. This is that screen, and it is also
 * the natural home for "add to home screen", sign-out, and the way out of a
 * wedged service worker.
 */
(function () {
  'use strict';

  var el = {};

  function fail(message) {
    el.error.textContent = message;
    el.error.hidden = false;
  }

  async function jsonOrThrow(resp, fallback) {
    if (resp.ok) return resp.json();
    var body = {};
    try { body = await resp.json(); } catch (e) { /* empty */ }
    throw new Error(body.error || fallback);
  }

  /* ----------------------------------------------------------- profile */

  async function loadProfile() {
    var p = await jsonOrThrow(
      await authFetch('/api/v1/student/profile'), 'Could not load your profile');
    el.name.value = p.display_name || '';
    el.school.value = p.school || '';
    el.goal.value = p.daily_goal || 20;
  }

  async function saveProfile() {
    el.save.disabled = true;
    el.saved.hidden = true;
    try {
      await jsonOrThrow(
        await authFetch('/api/v1/student/profile', {
          method: 'PUT',
          body: JSON.stringify({
            display_name: el.name.value.trim(),
            school: el.school.value.trim(),
            daily_goal: parseInt(el.goal.value, 10) || 20
          })
        }),
        'Could not save that');
      el.saved.hidden = false;
    } catch (e) {
      fail(e.message);
    }
    el.save.disabled = false;
  }

  /* ----------------------------------------------------------- courses */

  function courseRow(course) {
    var row = document.createElement('div');
    row.className = 'stu-row';
    var name = document.createElement('span');
    name.textContent = course.name;
    row.appendChild(name);
    return row;
  }

  async function loadCourses() {
    var body = await jsonOrThrow(
      await authFetch('/api/v1/student/courses'), 'Could not load your courses');
    var courses = body.courses || [];
    el.courses.innerHTML = '';
    if (!courses.length) {
      var none = document.createElement('div');
      none.className = 'stu-meta';
      none.textContent = 'No courses yet.';
      el.courses.appendChild(none);
      return;
    }
    courses.forEach(function (c) { el.courses.appendChild(courseRow(c)); });
  }

  async function addCourse() {
    var name = el.courseName.value.trim();
    if (!name) return;
    el.courseAdd.disabled = true;
    try {
      await jsonOrThrow(
        await authFetch('/api/v1/student/courses', {
          method: 'POST',
          body: JSON.stringify({ name: name })
        }),
        'Could not add that course');
      el.courseName.value = '';
      await loadCourses();
    } catch (e) {
      fail(e.message);
    }
    el.courseAdd.disabled = false;
  }

  /* ------------------------------------------------------- install etc */

  function wireInstall() {
    function show() {
      // Chromium: a real prompt we can fire from a button.
      if (window.analytiqCanInstall && window.analytiqCanInstall()) {
        el.installCard.hidden = false;
        el.install.hidden = false;
        el.installIos.hidden = true;
        return;
      }
      // iOS: no prompt exists, so show how to do it by hand. Without this
      // the card never appeared on an iPhone at all — which is most of the
      // audience for a student phone app.
      if (window.analytiqShouldExplainInstall && window.analytiqShouldExplainInstall()) {
        el.installCard.hidden = false;
        el.install.hidden = true;
        el.installIos.hidden = false;
      }
    }
    // The prompt may fire before or after this script runs, so listen and
    // also check once.
    window.addEventListener('analytiq:installable', show);
    show();

    el.install.addEventListener('click', function () {
      if (!window.analytiqInstall) return;
      window.analytiqInstall().then(function (accepted) {
        if (accepted) el.installCard.hidden = true;
      });
    });
  }

  /* The way back to the professor platform (D-046).
   *
   * Hidden by default and only shown for an account that has both
   * products: offering a student a switch to a platform they cannot use
   * would be an invitation to a locked door.
   *
   * Switching records the preference as well as navigating, so the next
   * sign-in on this device goes straight to the platform. "Switch" that
   * did not stick would have to be done again every time.
   */
  function wireSurfaceSwitch() {
    if (!el.surfaceCard || !el.surfaceSwitch) return;
    if (typeof isStudentOnly !== 'function' || isStudentOnly()) return;

    el.surfaceCard.hidden = false;
    el.surfaceSwitch.addEventListener('click', function () {
      rememberSurface(SURFACE_PORTAL);
      window.location.href = homeForSurface(SURFACE_PORTAL);
    });
  }

  /* Account deletion (D-049, D-050).
   *
   * Plain fetch rather than authFetch on purpose. authFetch treats any 401 as
   * an expired session and signs the student out, and this request must not
   * be retried with a refreshed token: a refreshed token is never "a recent
   * sign-in", so the retry would turn a magic-link user's valid delete into
   * "password required".
   */
  function wireDelete() {
    el.deleteOpen.addEventListener('click', function () {
      el.deleteOpen.hidden = true;
      el.deleteConfirm.hidden = false;
      el.deletePassword.focus();
    });
    el.deleteCancel.addEventListener('click', function () {
      el.deleteConfirm.hidden = true;
      el.deleteOpen.hidden = false;
      el.deletePassword.value = '';
      el.deleteError.hidden = true;
    });
    el.deleteGo.addEventListener('click', deleteAccount);
  }

  async function deleteAccount() {
    el.deleteGo.disabled = true;
    el.deleteError.hidden = true;
    try {
      var resp = await fetch('/api/users/delete', {
        method: 'DELETE',
        headers: {
          'Content-Type': 'application/json',
          'Authorization': 'Bearer ' + (localStorage.getItem('authToken') || '')
        },
        body: JSON.stringify({ password: el.deletePassword.value })
      });
      var body = {};
      try { body = await resp.json(); } catch (e) { /* empty */ }
      if (!resp.ok) {
        var message = body.error || 'Could not delete your account. Please try again.';
        if (resp.status === 401) message = 'Your session has ended. Sign in again, then come back here.';
        if (resp.status === 400) message = 'Enter your password, or sign in again with a link first.';
        throw new Error(message);
      }
      // Gone on the server, so nothing on this device should outlive it:
      // the session, the cached review queue, unsent ratings, the shell.
      try { localStorage.clear(); } catch (e) { /* private mode */ }
      var done = window.analytiqResetApp ? window.analytiqResetApp() : Promise.resolve();
      await done;
      window.location.href = '/login?reason=account_deleted';
    } catch (e) {
      el.deleteError.textContent = e.message;
      el.deleteError.hidden = false;
      el.deleteGo.disabled = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('stu-error'),
      name: document.getElementById('set-name'),
      school: document.getElementById('set-school'),
      goal: document.getElementById('set-goal'),
      save: document.getElementById('set-save'),
      saved: document.getElementById('set-saved'),
      courses: document.getElementById('set-courses'),
      courseName: document.getElementById('set-course-name'),
      courseAdd: document.getElementById('set-course-add'),
      installCard: document.getElementById('set-install-card'),
      install: document.getElementById('set-install'),
      installIos: document.getElementById('set-install-ios'),
      reset: document.getElementById('set-reset'),
      signout: document.getElementById('set-signout'),
      surfaceCard: document.getElementById('set-surface-card'),
      surfaceSwitch: document.getElementById('set-surface-switch'),
      deleteOpen: document.getElementById('set-delete-open'),
      deleteConfirm: document.getElementById('set-delete-confirm'),
      deletePassword: document.getElementById('set-delete-password'),
      deleteError: document.getElementById('set-delete-error'),
      deleteGo: document.getElementById('set-delete-go'),
      deleteCancel: document.getElementById('set-delete-cancel')
    };

    el.save.addEventListener('click', saveProfile);
    el.courseAdd.addEventListener('click', addCourse);
    wireInstall();
    wireSurfaceSwitch();
    wireDelete();

    el.reset.addEventListener('click', function () {
      var done = window.analytiqResetApp ? window.analytiqResetApp() : Promise.resolve();
      done.then(function () { window.location.reload(); });
    });

    el.signout.addEventListener('click', function () {
      if (typeof authManager !== 'undefined' && authManager && authManager.signOut) {
        authManager.signOut();
      } else {
        localStorage.removeItem('authToken');
        localStorage.removeItem('refreshToken');
        localStorage.removeItem('currentUser');
        window.location.href = '/login';
      }
    });

    loadProfile().catch(function (e) { fail(e.message); });
    loadCourses().catch(function (e) { fail(e.message); });
  });
})();
