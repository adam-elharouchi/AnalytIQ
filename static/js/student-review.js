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


  /* ------------------------------------------------------------- offline
   *
   * Reviewing is the one thing a student does that genuinely should work
   * without a signal — a train, a basement library, a lecture hall with no
   * bars. Scanning cannot (it needs a vision model) and says so instead.
   *
   * Two pieces:
   *
   *   - the queue is kept in localStorage, so opening the app offline
   *     shows the cards that were due when it last had a connection;
   *   - a rating that cannot be sent is queued and replayed on reconnect,
   *     in order. The card still advances on screen, because making a
   *     student sit on a card until the network returns is the behaviour
   *     the offline support exists to avoid.
   *
   * The server stays the authority. A replayed rating goes through the
   * same endpoint, so FSRS schedules it exactly as it would have live;
   * the only thing that changes is when it arrives.
   */
  var QUEUE_KEY = 'analytiq.review.queue';
  var PENDING_KEY = 'analytiq.review.pending';

  function readStore(key, fallback) {
    try {
      var raw = localStorage.getItem(key);
      return raw ? JSON.parse(raw) : fallback;
    } catch (e) {
      return fallback;  // private mode, cleared storage, corrupt value
    }
  }

  function writeStore(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch (e) {
      // Storage full or blocked. Offline support is a bonus; losing it
      // must not stop the session that is happening right now.
    }
  }

  function queuePending(cardId, rating) {
    var pending = readStore(PENDING_KEY, []);
    pending.push({ card_id: cardId, rating: rating, at: Date.now() });
    writeStore(PENDING_KEY, pending);
  }

  /** Replay queued ratings oldest first. Stops at the first failure so
   *  order is preserved and nothing is sent twice. */
  async function flushPending() {
    var pending = readStore(PENDING_KEY, []);
    if (!pending.length) return;

    var remaining = pending.slice();
    while (remaining.length) {
      var item = remaining[0];
      try {
        var resp = await authFetch('/api/v1/student/cards/' + item.card_id + '/review', {
          method: 'POST',
          body: JSON.stringify({ rating: item.rating })
        });
        if (!resp.ok) break;
        remaining.shift();
      } catch (e) {
        break;  // still offline
      }
    }
    writeStore(PENDING_KEY, remaining);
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
      // Offline, or the server is unreachable. Queue it and carry on: the
      // alternative is stranding the student on one card until the signal
      // comes back, which is exactly what offline support is for.
      queuePending(card.id, rating);
      if (rating === 1) queue.push(card);
      done += 1;
      index += 1;
      render();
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
    // Anything rated while offline goes first, so the queue that comes
    // back already reflects it.
    await flushPending();

    try {
      var resp = await authFetch('/api/v1/student/review/queue');
      if (!resp.ok) throw new Error('Could not load your review queue');
      var data = await resp.json();
      queue = data.cards || [];
      writeStore(QUEUE_KEY, queue);
      total = queue.length;
      if (!total) { finish(); return; }
      render();
    } catch (e) {
      // No network. Fall back to the cards that were due last time we had
      // one, which is what makes an installed app worth installing.
      queue = readStore(QUEUE_KEY, []);
      total = queue.length;
      if (!total) {
        showError('You are offline and there are no saved cards on this device yet.');
        finish();
        return;
      }
      showError('You are offline — reviewing saved cards. Your ratings will sync later.');
      render();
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
    window.addEventListener('online', function () { flushPending(); });
    load();
  });
})();
