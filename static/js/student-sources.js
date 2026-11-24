/* AnalytIQ Mobile — the Decks tab: every scan you have made.
 *
 * This screen exists because the tab did not. `_base.html` has linked
 * /student/sources from the bottom bar of every student page since Phase 2,
 * and with no template behind it the generic route fell through to
 * render_template("index.html") — so a quarter of the navigation, on every
 * screen, served the professor platform's desktop home page.
 *
 * Where a row goes depends on where the scan actually is, which is the other
 * thing that was missing: the home screen sends every source to /student/deck
 * regardless of status, so a scan still being read lands on an empty deck.
 *
 * House style: authFetch, no framework, textContent everywhere.
 */
(function () {
  'use strict';

  var el = {};

  function plural(n, word) { return n + ' ' + word + (n === 1 ? '' : 's'); }

  /** Where tapping this scan should take the student.
   *
   *  A scan mid-flight goes to the progress screen, a finished one to its
   *  deck, and a photographed problem to its solution — sending all three to
   *  /student/deck is how you show someone an empty page and call it a deck.
   */
  function destinationFor(s) {
    if (s.mode === 'problem') {
      return s.solutions > 0
        ? '/student/solve?source=' + encodeURIComponent(s.id)
        : '/student/solve';
    }
    if (s.status === 'ready') return '/student/deck?source=' + encodeURIComponent(s.id);
    return '/student/check?source=' + encodeURIComponent(s.id);
  }

  function pillFor(s) {
    if (s.status === 'failed') return { cls: 'stu-pill--err', text: 'Failed' };
    if (s.status === 'ready') return { cls: 'stu-pill--ok', text: 'Ready' };
    if (s.status === 'extracting') return { cls: 'stu-pill--info', text: 'Reading…' };
    if (s.status === 'generating') return { cls: 'stu-pill--info', text: 'Making cards…' };
    if (s.status === 'solving') return { cls: 'stu-pill--info', text: 'Solving…' };
    return { cls: 'stu-pill--warn', text: 'Not started' };
  }

  /** The one line under the title. Says what came out, not just what went in. */
  function summaryFor(s) {
    var parts = [];
    if (s.mode === 'problem') {
      parts.push(s.solutions > 0 ? plural(s.solutions, 'solution') : 'No solution yet');
    } else {
      parts.push(plural(s.page_count || 0, 'page'));
      if (s.status === 'ready') {
        // A ready scan that produced nothing is the case worth seeing, so it
        // is stated rather than left as a silent absence.
        if (!s.cards && !s.exercises) {
          parts.push('nothing generated yet');
        } else {
          if (s.cards) parts.push(plural(s.cards, 'card'));
          if (s.exercises) parts.push(plural(s.exercises, 'question'));
        }
      }
    }
    if (s.course && s.course.name) parts.push(s.course.name);
    return parts.join(' · ');
  }

  function dateFor(s) {
    if (!s.created_at) return '';
    try {
      return new Date(s.created_at).toLocaleDateString(undefined,
        { day: 'numeric', month: 'short' });
    } catch (e) {
      return '';
    }
  }

  function rowFor(s) {
    var a = document.createElement('a');
    a.className = 'stu-card stu-card--link';
    a.href = destinationFor(s);

    var row = document.createElement('div');
    row.className = 'stu-row';

    var title = document.createElement('span');
    title.className = 'stu-card__title';
    title.textContent = s.title || (s.mode === 'problem' ? 'A problem' : 'Untitled scan');
    row.appendChild(title);

    var pill = pillFor(s);
    var badge = document.createElement('span');
    badge.className = 'stu-pill ' + pill.cls;
    badge.textContent = pill.text;
    row.appendChild(badge);
    a.appendChild(row);

    var meta = document.createElement('div');
    meta.className = 'stu-meta';
    meta.style.marginTop = '0.35rem';
    meta.textContent = summaryFor(s);
    a.appendChild(meta);

    var when = dateFor(s);
    if (when) {
      var date = document.createElement('div');
      date.className = 'stu-meta';
      date.style.marginTop = '0.2rem';
      date.textContent = when;
      a.appendChild(date);
    }

    return a;
  }

  async function load() {
    try {
      var resp = await authFetch('/api/v1/student/sources');
      if (!resp.ok) throw new Error('Could not load your scans');
      var sources = (await resp.json()).sources || [];

      el.loading.hidden = true;

      if (!sources.length) {
        el.empty.hidden = false;
        return;
      }

      el.list.innerHTML = '';
      sources.forEach(function (s) { el.list.appendChild(rowFor(s)); });
      el.list.hidden = false;
      el.scan.hidden = false;
    } catch (e) {
      el.loading.hidden = true;
      el.error.textContent = e.message || String(e);
      el.error.hidden = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('stu-error'),
      loading: document.getElementById('sources-loading'),
      empty: document.getElementById('sources-empty'),
      list: document.getElementById('sources-list'),
      scan: document.getElementById('sources-scan')
    };
    load();
  });
})();
