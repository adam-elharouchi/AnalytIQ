/* AnalytIQ Mobile — the source deck (spec §9).
 *
 * Shows what was generated from one source, with the sentence each item came
 * from, and reports how many items the grounding validator dropped.
 */
(function () {
  'use strict';

  var sourceId = new URLSearchParams(window.location.search).get('source');
  var pollTimer = null;
  var POLL_MS = 2500;
  var el = {};

  function showError(message) { el.error.textContent = message; el.error.hidden = false; }

  function pill(cls, text) {
    var s = document.createElement('span');
    s.className = 'stu-pill ' + cls;
    s.textContent = text;
    return s;
  }

  /** The source sentence, shown under every item. This is the provenance that
   *  makes the deck checkable: tap through to the page it came from. */
  function quoteBlock(quote, pageNo) {
    var wrap = document.createElement('div');
    wrap.className = 'stu-meta';
    wrap.style.marginTop = '0.5rem';
    wrap.style.borderLeft = '2px solid var(--border-color)';
    wrap.style.paddingLeft = '0.6rem';
    var q = document.createElement('div');
    q.textContent = '“' + (quote || '') + '”';
    wrap.appendChild(q);
    if (pageNo) {
      var p = document.createElement('div');
      p.style.marginTop = '0.25rem';
      p.textContent = 'Page ' + pageNo;
      wrap.appendChild(p);
    }
    return wrap;
  }

  function renderCard(card) {
    var box = document.createElement('div');
    box.className = 'stu-card';

    var head = document.createElement('div');
    head.className = 'stu-row';
    var title = document.createElement('span');
    title.className = 'stu-card__title';
    title.textContent = card.type === 'cloze' ? 'Fill the blank' : 'Flashcard';
    head.appendChild(title);
    if (card.user_edited) head.appendChild(pill('stu-pill--info', 'Edited'));
    if (card.status === 'suspended') head.appendChild(pill('stu-pill--warn', 'Suspended'));
    box.appendChild(head);

    var front = document.createElement('div');
    front.style.marginTop = '0.5rem';
    front.textContent = card.front;
    box.appendChild(front);

    var back = document.createElement('div');
    back.className = 'stu-meta';
    back.style.marginTop = '0.35rem';
    back.textContent = card.back;
    box.appendChild(back);

    box.appendChild(quoteBlock(card.source_quote, card.page_no));

    var actions = document.createElement('div');
    actions.className = 'stu-row';
    actions.style.marginTop = '0.5rem';
    var spacer = document.createElement('span');
    var del = document.createElement('button');
    del.className = 'stu-btn stu-btn--ghost';
    del.textContent = 'Delete';
    del.addEventListener('click', function () { deleteCard(card.id, box, del); });
    actions.appendChild(spacer);
    actions.appendChild(del);
    box.appendChild(actions);
    return box;
  }

  function renderExercise(ex) {
    var box = document.createElement('div');
    box.className = 'stu-card';

    var head = document.createElement('div');
    head.className = 'stu-row';
    var title = document.createElement('span');
    title.className = 'stu-card__title';
    title.textContent = ({ mcq: 'Multiple choice', numeric: 'Numeric', short: 'Short answer' })[ex.type] || ex.type;
    head.appendChild(title);
    box.appendChild(head);

    var prompt = document.createElement('div');
    prompt.style.marginTop = '0.5rem';
    prompt.textContent = ex.prompt;
    box.appendChild(prompt);

    if (ex.type === 'mcq' && ex.options) {
      var list = document.createElement('ul');
      list.className = 'stu-meta';
      list.style.margin = '0.5rem 0 0 1rem';
      ex.options.forEach(function (opt) {
        var li = document.createElement('li');
        li.textContent = opt;
        list.appendChild(li);
      });
      box.appendChild(list);
    }

    box.appendChild(quoteBlock(ex.source_quote, ex.page_no));
    return box;
  }

  async function deleteCard(id, box, button) {
    button.disabled = true;
    try {
      var resp = await authFetch('/api/v1/student/cards/' + id, { method: 'DELETE' });
      if (!resp.ok) throw new Error('Could not delete that card');
      box.remove();
    } catch (e) {
      showError(e.message);
      button.disabled = false;
    }
  }

  function renderGrounding(gen) {
    if (!gen) { el.grounding.hidden = true; return; }
    el.grounding.hidden = false;
    el.kept.textContent = gen.items_generated + ' item' + (gen.items_generated === 1 ? '' : 's') + ' made';

    var dropped = gen.items_rejected || 0;

    // The pill states what is actually true of this deck, not a slogan.
    el.pill.hidden = false;
    if (dropped) {
      el.pill.className = 'stu-pill stu-pill--warn';
      el.pill.textContent = dropped + ' dropped';
    } else {
      el.pill.className = 'stu-pill stu-pill--ok';
      el.pill.textContent = 'All traced to your pages';
    }

    if (!dropped) {
      el.dropped.textContent = 'Every item was traced back to a sentence on your pages.';
      el.showDropped.hidden = true;
      return;
    }
    el.dropped.textContent =
      dropped + ' item' + (dropped === 1 ? ' was' : 's were') +
      ' dropped because ' + (dropped === 1 ? 'it' : 'they') +
      ' could not be traced to a sentence on your pages.';
    el.showDropped.hidden = false;
    el.showDropped.onclick = function () {
      el.droppedList.hidden = !el.droppedList.hidden;
      if (el.droppedList.childNodes.length) return;
      (gen.rejected_samples || []).forEach(function (r) {
        var d = document.createElement('div');
        d.className = 'stu-meta';
        d.style.marginBottom = '0.5rem';
        d.textContent = '“' + (r.quote || '(no quote)') + '” — ' + (r.detail || r.reason);
        el.droppedList.appendChild(d);
      });
    };
  }

  async function load() {
    var resp = await authFetch('/api/v1/student/sources/' + sourceId + '/deck');
    if (!resp.ok) { showError('Could not load that deck'); return; }
    var deck = await resp.json();

    document.getElementById('deck-title').textContent = deck.source.title || 'Deck';

    if (deck.source.status === 'generating') {
      el.generating.hidden = false;
      if (!pollTimer) pollTimer = setInterval(load, POLL_MS);
      return;
    }
    el.generating.hidden = true;
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }

    if (deck.generation && deck.generation.status === 'failed') {
      el.failed.hidden = false;
      el.failedReason.textContent = deck.generation.error || 'Something went wrong. Your pages are safe.';
    } else {
      el.failed.hidden = true;
    }

    renderGrounding(deck.generation);

    el.cards.innerHTML = '';
    el.exercises.innerHTML = '';
    (deck.cards || []).forEach(function (c) { el.cards.appendChild(renderCard(c)); });
    (deck.exercises || []).forEach(function (e) { el.exercises.appendChild(renderExercise(e)); });

    var any = (deck.cards || []).length + (deck.exercises || []).length;
    el.cardsHeading.hidden = !(deck.cards || []).length;
    el.exHeading.hidden = !(deck.exercises || []).length;
    el.empty.hidden = any > 0 || deck.source.status === 'generating';
  }

  async function generate(regenerate) {
    try {
      var resp = await authFetch('/api/v1/student/sources/' + sourceId + '/generate', {
        method: 'POST',
        body: JSON.stringify({ regenerate: !!regenerate })
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Could not start');
      el.generating.hidden = false;
      el.failed.hidden = true;
      if (!pollTimer) pollTimer = setInterval(load, POLL_MS);
    } catch (e) {
      showError(e.message);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('stu-error'),
      generating: document.getElementById('deck-generating'),
      failed: document.getElementById('deck-failed'),
      failedReason: document.getElementById('deck-failed-reason'),
      grounding: document.getElementById('deck-grounding'),
      kept: document.getElementById('deck-kept'),
      pill: document.getElementById('deck-grounding-pill'),
      dropped: document.getElementById('deck-dropped'),
      showDropped: document.getElementById('deck-show-dropped'),
      droppedList: document.getElementById('deck-dropped-list'),
      empty: document.getElementById('deck-empty'),
      cards: document.getElementById('deck-cards'),
      exercises: document.getElementById('deck-exercises'),
      cardsHeading: document.getElementById('deck-cards-heading'),
      exHeading: document.getElementById('deck-ex-heading')
    };

    if (!sourceId) { showError('No deck selected.'); return; }
    document.getElementById('deck-generate').addEventListener('click', function () { generate(false); });
    document.getElementById('deck-retry').addEventListener('click', function () { generate(false); });
    load();
  });
})();
