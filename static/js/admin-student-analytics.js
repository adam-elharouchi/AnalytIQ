/* Student analytics dashboard (Phase 6). Superadmin only; the API enforces it.
 *
 * Every figure here is an aggregate — the endpoints cannot return a student's
 * text, by construction rather than by filtering here. See
 * services/student/analytics.py and tests/integration/test_analytics_privacy.py.
 *
 * The one presentational rule worth stating: a null is rendered as "no data
 * yet", never as 0 or 0%. The service layer is careful to distinguish them and
 * it would be undone by a dashboard that prints 0% for an empty pilot.
 */
(function () {
  'use strict';

  var el = {};

  function pct(value) {
    return value === null || value === undefined ? null : (value * 100).toFixed(1) + '%';
  }

  /** Per-unit costs need four places — a page costs fractions of a cent.
   *  A total does not: "$3.4800" reads like a rate, not a sum. */
  function money(value, places) {
    if (value === null || value === undefined) return null;
    return '$' + Number(value).toFixed(places === undefined ? 4 : places);
  }

  function num(value) {
    return value === null || value === undefined ? null : Number(value).toLocaleString();
  }

  /** One stat card. `tone` is 'good' | 'warn' | undefined. */
  function stat(label, value, hint, tone) {
    var card = document.createElement('div');
    card.className = 'an-stat' + (tone ? ' an-stat--' + tone : '');

    var l = document.createElement('div');
    l.className = 'an-stat__label';
    l.textContent = label;
    card.appendChild(l);

    var v = document.createElement('div');
    v.className = 'an-stat__value' + (value === null ? ' an-stat__value--empty' : '');
    v.textContent = value === null ? 'No data yet' : value;
    card.appendChild(v);

    if (hint) {
      var h = document.createElement('div');
      h.className = 'an-stat__hint';
      h.textContent = hint;
      card.appendChild(h);
    }
    return card;
  }

  function fill(container, cards) {
    container.innerHTML = '';
    cards.forEach(function (c) { container.appendChild(c); });
  }

  /** Higher is worse for these, so flag them past a threshold. */
  function rateTone(value, warnAbove) {
    if (value === null || value === undefined) return undefined;
    return value > warnAbove ? 'warn' : 'good';
  }

  async function load(days) {
    el.error.style.display = 'none';
    try {
      var resp = await authFetch('/api/v1/admin/student-analytics/overview?days=' + days);
      if (!resp.ok) {
        var body = {};
        try { body = await resp.json(); } catch (e) { /* empty */ }
        throw new Error(body.error || 'Could not load the numbers');
      }
      var data = await resp.json();
      render(data);
    } catch (e) {
      el.error.textContent = e.message;
      el.error.style.display = 'block';
    }
  }

  function render(d) {
    el.window.textContent = 'Last ' + d.days + ' days';
    el.floor.textContent = d.min_cohort;

    var c = d.cost;
    fill(el.cost, [
      stat('Cost per page', money(c.cost_per_page_usd),
           c.cost_per_page_usd === null ? 'Set GEMINI_PRICE_PER_MTOK_IN/OUT' : 'Sets the daily limit'),
      stat('Cost per card', money(c.cost_per_card_usd)),
      stat('Cost per solution', money(c.cost_per_solution_usd)),
      stat('Spend in window', money(c.estimated_cost_usd, 2)),
      stat('Monthly run rate', c.monthly_run_rate_usd === null ? null
           : '$' + Number(c.monthly_run_rate_usd).toFixed(2), 'Budget is ~$50'),
      stat('Pages extracted', num(c.pages_extracted)),
      stat('Tokens in / out', num(c.tokens_in) + ' / ' + num(c.tokens_out))
    ]);

    var g = d.generation, s = d.solve, m = d.marking, p = d.provider, l = d.learning;
    fill(el.quality, [
      stat('Items rejected', pct(g.reject_rate),
           'Quotes not found on the page', rateTone(g.reject_rate, 0.3)),
      stat('Solutions verified', pct(s.verified_rate),
           'Every step computed', s.verified_rate === null ? undefined
             : (s.verified_rate >= 0.8 ? 'good' : 'warn')),
      stat('Engine corrected the AI', pct(s.mismatch_rate),
           'A run of these means the prompt is slipping', rateTone(s.mismatch_rate, 0.2)),
      stat('Points claimed unevidenced', pct(m.ungrounded_rate),
           'Marker paraphrasing instead of quoting', rateTone(m.ungrounded_rate, 0.2)),
      stat('Fell back to a second model', pct(p.fallback_rate),
           p.primary_model, rateTone(p.fallback_rate, 0.1)),
      stat('Rated "Again"', pct(l.again_rate), 'High means the cards are too hard')
    ]);

    var a = d.adoption;
    fill(el.adoption, [
      stat('Active students', a.active_students === null ? null : num(a.active_students),
           a.students_suppressed ? 'Hidden: fewer than ' + d.min_cohort : ''),
      stat('Scans created', num(a.sources_created)),
      stat('Reviews', num(l.reviews)),
      stat('Solutions', num(d.cost.solutions))
    ]);
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('an-error'),
      window: document.getElementById('an-window'),
      floor: document.getElementById('an-floor'),
      cost: document.getElementById('an-cost'),
      quality: document.getElementById('an-quality'),
      adoption: document.getElementById('an-adoption'),
      days: document.getElementById('an-days')
    };
    el.days.addEventListener('change', function () { load(el.days.value); });
    load(el.days.value);
  });
})();
