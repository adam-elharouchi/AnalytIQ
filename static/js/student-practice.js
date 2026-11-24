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
      var input = document.createElement('input');
      input.type = ex.type === 'numeric' ? 'text' : 'text';
      input.inputMode = ex.type === 'numeric' ? 'decimal' : 'text';
      input.className = 'stu-page__text';
      input.style.minHeight = '3rem';
      input.style.fontFamily = 'var(--font-family)';
      input.id = 'practice-input';
      input.placeholder = ex.type === 'numeric' ? 'Your answer' : 'Your answer in a sentence or two';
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

      el.verdict.textContent = result.feedback;
      el.verdict.className = result.correct === true ? 'stu-pill stu-pill--ok'
        : (result.correct === false ? 'stu-pill stu-pill--err' : 'stu-pill stu-pill--info');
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

  function finish() {
    el.card.hidden = true;
    el.done.hidden = false;
    el.score.textContent = answered
      ? 'You got ' + correct + ' of ' + answered + ' right.'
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
