/* AnalytIQ Mobile — home (spec §9): cards due today, start review, scan. */
(function () {
  'use strict';
  var el = {};

  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }

  /** Where a scan should open, by where it actually is.
   *
   *  Kept in step with student-sources.js. Sending a scan that is still being
   *  read to /student/deck shows the student an empty deck and no reason for
   *  it; the progress screen is the honest destination.
   */
  function destinationFor(s) {
    if (s.mode === 'problem') return '/student/solve?source=' + encodeURIComponent(s.id);
    if (s.status === 'ready') return '/student/deck?source=' + encodeURIComponent(s.id);
    return '/student/check?source=' + encodeURIComponent(s.id);
  }

  /** The status pill, in words rather than database values.
   *
   *  Kept in step with student-sources.js — there is no module system here,
   *  so the two screens each carry it. Showing raw 'extracting' on one screen
   *  and 'Reading…' on the other is the same fact in two voices.
   */
  function pillFor(s) {
    if (s.status === 'failed') return { cls: 'stu-pill--err', text: 'Failed' };
    if (s.status === 'ready') return { cls: 'stu-pill--ok', text: 'Ready' };
    if (s.status === 'extracting') return { cls: 'stu-pill--info', text: 'Reading…' };
    if (s.status === 'generating') return { cls: 'stu-pill--info', text: 'Making cards…' };
    if (s.status === 'solving') return { cls: 'stu-pill--info', text: 'Solving…' };
    return { cls: 'stu-pill--warn', text: 'Not started' };
  }

  function truncate(text, n) {
    text = String(text || '');
    return text.length > n ? text.slice(0, n - 1) + '\u2026' : text;
  }

  /** Short answers saved without a mark, and the button that marks them.
   *
   *  Phase 4c built POST /attempts/<id>/mark and GET /attempts/unmarked so a
   *  student is never stuck with an answer the daily cap or a model outage
   *  left unscored — and then shipped with nothing calling either, which
   *  meant every such answer stayed unmarked forever. This is that path.
   *
   *  Marking is per answer rather than a "mark all" sweep, for the same
   *  reason the endpoint is: one tap should not be able to spend a whole
   *  day's allowance.
   */
  async function markOne(attemptId, card, button) {
    button.disabled = true;
    button.textContent = 'Marking…';
    try {
      var resp = await authFetch('/api/v1/student/attempts/' + encodeURIComponent(attemptId) +
                                 '/mark', { method: 'POST' });
      var body = {};
      try { body = await resp.json(); } catch (e) { /* empty body */ }

      if (!resp.ok) {
        // 429 is the daily cap, which deserves its own wording: the answer is
        // still saved and can be marked tomorrow.
        button.disabled = false;
        button.textContent = 'Mark';
        var problem = document.createElement('div');
        problem.className = 'stu-meta';
        problem.style.marginTop = '0.4rem';
        problem.style.color = 'var(--color-warning-text)';
        problem.textContent = body.error || 'Could not mark that just now.';
        card.appendChild(problem);
        return;
      }

      button.remove();
      var result = document.createElement('div');
      result.className = 'stu-meta';
      result.style.marginTop = '0.4rem';
      result.textContent = body.feedback || 'Marked.';
      card.appendChild(result);
    } catch (e) {
      button.disabled = false;
      button.textContent = 'Mark';
    }
  }

  function unmarkedCard(a) {
    var card = document.createElement('div');
    card.className = 'stu-card';

    var prompt = document.createElement('div');
    prompt.className = 'stu-card__title';
    prompt.textContent = truncate(a.prompt, 90) || 'A question';
    card.appendChild(prompt);

    var answer = document.createElement('div');
    answer.className = 'stu-meta';
    answer.style.marginTop = '0.3rem';
    answer.textContent = '\u201c' + truncate(a.answer, 140) + '\u201d';
    card.appendChild(answer);

    var button = document.createElement('button');
    button.className = 'stu-btn stu-btn--primary stu-btn--block';
    button.style.marginTop = '0.75rem';
    button.textContent = 'Mark';
    button.addEventListener('click', function () { markOne(a.id, card, button); });
    card.appendChild(button);

    return card;
  }

  async function loadUnmarked() {
    try {
      var resp = await authFetch('/api/v1/student/attempts/unmarked');
      if (!resp.ok) return;  // never block the home screen on this
      var attempts = (await resp.json()).attempts || [];
      if (!attempts.length) return;

      el.unmarked.innerHTML = '';
      attempts.slice(0, 10).forEach(function (a) {
        el.unmarked.appendChild(unmarkedCard(a));
      });
      el.unmarkedWrap.hidden = false;
    } catch (e) {
      // Same: a failure here must not stop the student reviewing.
    }
  }

  async function load() {
    try {
      // The browser's time zone, so "today" and the streak follow its midnight.
      var tz = '';
      try { tz = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) { /* the server counts in UTC */ }
      var resp = await authFetch('/api/v1/student/home' + (tz ? '?tz=' + encodeURIComponent(tz) : ''));
      if (!resp.ok) throw new Error('Could not load your home screen');
      var home = await resp.json();

      el.due.textContent = home.due_today
        ? plural(home.due_today, 'card') + ' due'
        : 'Nothing due right now';
      el.goal.textContent = home.reviewed_today
        ? 'Reviewed ' + home.reviewed_today + ' of ' + home.daily_goal + ' today'
        : 'Daily goal: ' + home.daily_goal;

      if (home.streak_days > 0) {
        el.streak.hidden = false;
        el.streak.textContent = plural(home.streak_days, 'day') + ' streak';
      }

      el.review.disabled = home.due_today === 0;

      var sources = home.recent_sources || [];
      el.recentHeading.hidden = sources.length === 0;
      el.recent.innerHTML = '';
      sources.forEach(function (s) {
        var a = document.createElement('a');
        a.className = 'stu-card';
        a.style.display = 'block';
        a.style.textDecoration = 'none';
        a.style.color = 'inherit';
        a.href = destinationFor(s);

        var row = document.createElement('div');
        row.className = 'stu-row';
        var title = document.createElement('span');
        title.className = 'stu-card__title';
        title.textContent = s.title || 'Untitled scan';
        row.appendChild(title);

        var tone = pillFor(s);
        var pill = document.createElement('span');
        pill.className = 'stu-pill ' + tone.cls;
        pill.textContent = tone.text;
        row.appendChild(pill);
        a.appendChild(row);

        var meta = document.createElement('div');
        meta.className = 'stu-meta';
        meta.textContent = plural(s.page_count || 0, 'page');
        a.appendChild(meta);
        el.recent.appendChild(a);
      });
    } catch (e) {
      el.error.textContent = e.message;
      el.error.hidden = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('stu-error'),
      due: document.getElementById('home-due'),
      goal: document.getElementById('home-goal'),
      streak: document.getElementById('home-streak'),
      review: document.getElementById('home-review'),
      recent: document.getElementById('home-recent'),
      recentHeading: document.getElementById('home-recent-heading'),
      unmarked: document.getElementById('home-unmarked'),
      unmarkedWrap: document.getElementById('home-unmarked-wrap')
    };
    el.review.addEventListener('click', function () { window.location.href = '/student/review'; });
    document.getElementById('home-scan').addEventListener('click', function () {
      window.location.href = '/student/scan';
    });
    load();
    loadUnmarked();
  });
})();
