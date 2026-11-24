/* AnalytIQ Mobile — home (spec §9): cards due today, start review, scan. */
(function () {
  'use strict';
  var el = {};

  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }

  async function load() {
    try {
      var resp = await authFetch('/api/v1/student/home');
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
        a.href = '/student/deck?source=' + encodeURIComponent(s.id);

        var row = document.createElement('div');
        row.className = 'stu-row';
        var title = document.createElement('span');
        title.className = 'stu-card__title';
        title.textContent = s.title || 'Untitled scan';
        row.appendChild(title);

        var pill = document.createElement('span');
        pill.className = 'stu-pill ' + (s.status === 'ready' ? 'stu-pill--ok' :
          (s.status === 'failed' ? 'stu-pill--err' : 'stu-pill--info'));
        pill.textContent = s.status;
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
      recentHeading: document.getElementById('home-recent-heading')
    };
    el.review.addEventListener('click', function () { window.location.href = '/student/review'; });
    document.getElementById('home-scan').addEventListener('click', function () {
      window.location.href = '/student/scan';
    });
    load();
  });
})();
