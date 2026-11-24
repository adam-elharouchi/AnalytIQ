/* AnalytIQ Mobile — practice session (spec §9).
 *
 * One question at a time, instant feedback, and a link back to the page the
 * question came from. Answers are graded on the server; the correct answer is
 * never in the page before the student has submitted.
 */
(function () {
  'use strict';

  var params = new URLSearchParams(window.location.search);
  var exercises = [], index = 0, correct = 0, answered = 0;
  var el = {};

  function showError(m) { el.error.textContent = m; el.error.hidden = false; }

  function renderAnswerInput(ex) {
    el.answer.innerHTML = '';
    if (ex.type === 'mcq' && ex.options) {
      ex.options.forEach(function (opt, i) {
        var id = 'opt-' + i;
        var label = document.createElement('label');
        label.className = 'stu-card';
        label.style.display = 'flex';
        label.style.gap = '0.6rem';
        label.style.alignItems = 'center';
        label.style.marginBottom = '0.5rem';
        label.style.cursor = 'pointer';

        var radio = document.createElement('input');
        radio.type = 'radio';
        radio.name = 'answer';
        radio.value = opt;
        radio.id = id;
        label.appendChild(radio);

        var text = document.createElement('span');
        text.textContent = opt;
        label.appendChild(text);
        el.answer.appendChild(label);
      });
    } else {
      // A short answer is marked point by point, so the student has to be
      // able to read back what they wrote. A one-line input hid all but the
      // first clause of it.
      var isShort = ex.type !== 'numeric';
      var input = document.createElement(isShort ? 'textarea' : 'input');
      if (!isShort) {
        input.type = 'text';
        input.inputMode = 'decimal';
      } else {
        input.rows = 4;
      }
      input.className = 'stu-page__text';
      input.style.minHeight = isShort ? '6rem' : '3rem';
      input.style.fontFamily = 'var(--font-family)';
      input.id = 'practice-input';
      input.placeholder = isShort ? 'Your answer in a sentence or two' : 'Your answer';
      el.answer.appendChild(input);
    }
  }

  function currentAnswer(ex) {
    if (ex.type === 'mcq') {
      var picked = el.answer.querySelector('input[name="answer"]:checked');
      return picked ? picked.value : null;
    }
    var input = document.getElementById('practice-input');
    return input ? input.value : null;
  }

  function render() {
    if (index >= exercises.length) { finish(); return; }
    var ex = exercises[index];
    el.card.hidden = false;
    el.count.textContent = (index + 1) + ' of ' + exercises.length;
    el.prompt.textContent = ex.prompt;
    renderAnswerInput(ex);
    el.feedback.hidden = true;
    el.submit.hidden = false;
    el.submit.disabled = false;
  }

  async function submit() {
    var ex = exercises[index];
    var answer = currentAnswer(ex);
    if (answer === null || String(answer).trim() === '') {
      showError('Give an answer first.');
      return;
    }
    el.error.hidden = true;
    el.submit.disabled = true;

    try {
      var resp = await authFetch('/api/v1/student/exercises/' + ex.id + '/attempt', {
        method: 'POST',
        body: JSON.stringify({ answer: answer })
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Could not check that answer');
      var result = await resp.json();

      answered += 1;
      if (result.correct) correct += 1;
      // A short answer is scored out of its marking points, so partial credit
      // counts as partial — rounding 2 of 3 up to "right" or down to "wrong"
      // would make the session score say something the marking did not.
      else if (typeof result.score === 'number' && result.score > 0) correct += result.score;

      setVerdict(result);
      renderCriteria(result.criteria);
      el.explanation.textContent = result.explanation || '';
      el.quote.textContent = ex.source_quote
        ? '“' + ex.source_quote + '”' + (ex.page_no ? ' — page ' + ex.page_no : '')
        : '';
      el.feedback.hidden = false;
      el.submit.hidden = true;
    } catch (e) {
      showError(e.message);
      el.submit.disabled = false;
    }
  }

  /** The pill above the feedback.
   *
   *  Partial credit gets its own colour. A short answer that earned 2 of 3
   *  points is not "wrong", and showing it in the same red as a wrong
   *  multiple choice tells the student something untrue about their work.
   *
   *  When there are marking points the pill stays a short label and the
   *  detail lives in the list below it, which names the missing point in a
   *  more readable form than a sentence squeezed into a pill.
   */
  function setVerdict(result) {
    var criteria = result.criteria || [];
    var tone = 'stu-pill--info';
    if (typeof result.score === 'number') {
      tone = result.score >= 1 ? 'stu-pill--ok'
        : (result.score > 0 ? 'stu-pill--warn' : 'stu-pill--err');
    } else if (result.correct === true) {
      tone = 'stu-pill--ok';
    } else if (result.correct === false) {
      tone = 'stu-pill--err';
    }
    el.verdict.className = 'stu-pill ' + tone;

    if (criteria.length) {
      var met = criteria.filter(function (c) { return c.met; }).length;
      el.verdict.textContent = met + ' of ' + criteria.length + ' points';
    } else {
      el.verdict.textContent = result.feedback;
    }
  }

  /** Per-marking-point feedback for a short answer.
   *
   *  Three states, and the middle one matters: a point the marker claimed but
   *  could not evidence from the student's own words is shown as "we could not
   *  find where you said this", not as "you missed this". They are different
   *  claims and only one of them is something we actually know.
   */
  function renderCriteria(criteria) {
    el.criteria.innerHTML = '';
    if (!criteria || !criteria.length) {
      el.criteria.hidden = true;
      return;
    }

    criteria.forEach(function (c) {
      var li = document.createElement('li');
      li.className = 'stu-crit' + (c.met ? ' stu-crit--met' : '');

      var mark = document.createElement('span');
      mark.className = 'stu-crit__mark';
      mark.textContent = c.met ? '\u2713' : '\u2013';
      mark.setAttribute('aria-label', c.met ? 'covered' : 'not covered');
      li.appendChild(mark);

      var body = document.createElement('div');

      var point = document.createElement('div');
      point.className = 'stu-crit__point';
      point.textContent = c.point;
      body.appendChild(point);

      if (c.met && c.evidence) {
        var ev = document.createElement('div');
        ev.className = 'stu-crit__evidence';
        ev.textContent = '\u201c' + c.evidence + '\u201d';
        body.appendChild(ev);
      } else if (c.claimed_without_evidence) {
        var warn = document.createElement('div');
        warn.className = 'stu-crit__note';
        warn.textContent = 'We could not find where you said this, so it was not counted.';
        body.appendChild(warn);
      } else if (c.note) {
        var note = document.createElement('div');
        note.className = 'stu-crit__note';
        note.textContent = c.note;
        body.appendChild(note);
      }

      li.appendChild(body);
      el.criteria.appendChild(li);
    });
    el.criteria.hidden = false;
  }

  function finish() {
    el.card.hidden = true;
    el.done.hidden = false;
    // `correct` carries partial credit from short answers, so it is not an
    // integer. Rounding to one decimal and dropping a trailing .0 keeps
    // "3 of 4" reading like a score rather than like a bug.
    var shown = Math.round(correct * 10) / 10;
    el.score.textContent = answered
      ? 'You got ' + shown + ' of ' + answered + ' right.'
      : 'No questions answered.';
  }

  async function load() {
    var query = [];
    if (params.get('source')) query.push('source_id=' + encodeURIComponent(params.get('source')));
    if (params.get('course')) query.push('course_id=' + encodeURIComponent(params.get('course')));
    try {
      var resp = await authFetch('/api/v1/student/practice' + (query.length ? '?' + query.join('&') : ''));
      if (!resp.ok) throw new Error('Could not load practice questions');
      exercises = (await resp.json()).exercises || [];
      if (!exercises.length) { el.empty.hidden = false; return; }
      render();
    } catch (e) {
      showError(e.message);
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    el = {
      error: document.getElementById('stu-error'),
      card: document.getElementById('practice-card'),
      count: document.getElementById('practice-count'),
      prompt: document.getElementById('practice-prompt'),
      answer: document.getElementById('practice-answer'),
      submit: document.getElementById('practice-submit'),
      feedback: document.getElementById('practice-feedback'),
      verdict: document.getElementById('practice-verdict'),
      criteria: document.getElementById('practice-criteria'),
      explanation: document.getElementById('practice-explanation'),
      quote: document.getElementById('practice-quote'),
      next: document.getElementById('practice-next'),
      done: document.getElementById('practice-done'),
      score: document.getElementById('practice-score'),
      empty: document.getElementById('practice-empty')
    };
    el.submit.addEventListener('click', submit);
    el.next.addEventListener('click', function () { index += 1; render(); });
    load();
  });
})();
