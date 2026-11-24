/* AnalytIQ Mobile — review session (spec §9).
 *
 * Card front, tap to flip, four rating buttons, progress bar. The schedule is
 * decided server-side by a fixed algorithm; this screen only reports the
 * rating and shows when the card will come back.
 */
(function () {
  'use strict';

  var queue = [], index = 0, total = 0, done = 0;
  var el = {};

  function showError(m) { el.error.textContent = m; el.error.hidden = false; }

  function humanInterval(minutes) {
    if (minutes < 60) return Math.max(1, Math.round(minutes)) + 'm';
    if (minutes < 60 * 24) return Math.round(minutes / 60) + 'h';
    var days = Math.round(minutes / (60 * 24));
    if (days < 30) return days + 'd';
    if (days < 365) return Math.round(days / 30) + 'mo';
    return (days / 365).toFixed(1) + 'y';
  }

  function render() {
    if (index >= queue.length) { finish(); return; }
    var card = queue[index];

    el.card.hidden = false;
    el.progress.hidden = false;
    el.bar.style.width = total ? Math.round((done / total) * 100) + '%' : '0%';
    el.count.textContent = (done + 1) + ' of ' + total;

    el.front.textContent = card.front;
    el.back.textContent = card.back;
    el.quote.textContent = card.source_quote
      ? '“' + card.source_quote + '”' + (card.page_no ? ' — page ' + card.page_no : '')
      : '';

    el.backWrap.hidden = true;
    el.ratings.hidden = true;
    el.show.hidden = false;

    var intervals = card.intervals || {};
    ['again', 'hard', 'good', 'easy'].forEach(function (name) {
      var span = el.ratings.querySelector('[data-interval="' + name + '"]');
      if (span) span.textContent = intervals[name] != null ? humanInterval(intervals[name]) : '';
    });
  }

  function reveal() {
    el.backWrap.hidden = false;
    el.ratings.hidden = false;
    el.show.hidden = true;
  }

  async function rate(rating) {
    var card = queue[index];
    Array.prototype.forEach.call(el.ratings.querySelectorAll('button'), function (b) { b.disabled = true; });
    try {
      var resp = await authFetch('/api/v1/student/cards/' + card.id + '/review', {
        method: 'POST',
        body: JSON.stringify({ rating: rating })
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Could not save that review');

      // "Again" means the card has not been learned: it comes back in this
      // session rather than disappearing until tomorrow.
      if (rating === 1) {
        queue.push(card);
      }
      done += 1;
      index += 1;
      render();
    } catch (e) {
      showError(e.message);
    } finally {
      Array.prototype.forEach.call(el.ratings.querySelectorAll('button'), function (b) { b.disabled = false; });
    }
  }

  function finish() {
    el.card.hidden = true;
    el.progress.hidden = true;
    el.done.hidden = false;
    el.doneCount.textContent = done
      ? 'You reviewed ' + done + ' card' + (done === 1 ? '' : 's') + '.'
      : 'Nothing was due.';
  }

  async function load() {
    try {
      var resp = await authFetch('/api/v1/student/review/queue');
      if (!resp.ok) throw new Error('Could not load your review queue');
      var data = await resp.json();
      queue = data.cards || [];
      total = queue.length;
      if (!total) { finish(); return; }
      render();
    } catch (e) {
      showError(e.message);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('stu-error'),
      card: document.getElementById('review-card'),
      progress: document.getElementById('review-progress'),
      bar: document.getElementById('review-bar'),
      count: document.getElementById('review-count'),
      front: document.getElementById('review-front'),
      back: document.getElementById('review-back'),
      backWrap: document.getElementById('review-back-wrap'),
      quote: document.getElementById('review-quote'),
      show: document.getElementById('review-show'),
      ratings: document.getElementById('review-ratings'),
      done: document.getElementById('review-done'),
      doneCount: document.getElementById('review-done-count')
    };

    el.show.addEventListener('click', reveal);
    el.front.addEventListener('click', reveal);  // tap the card to flip
    Array.prototype.forEach.call(el.ratings.querySelectorAll('button'), function (b) {
      b.addEventListener('click', function () { rate(parseInt(b.dataset.rating, 10)); });
    });
    load();
  });
})();
