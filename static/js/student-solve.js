/* AnalytIQ Mobile — solve mode (spec §8.5, Phase 4b).
 *
 * Photograph one problem, get a worked solution where every value was computed
 * by SymPy rather than written by the model. This file's job is to be honest
 * about which of the three outcomes came back:
 *
 *   verified        every step computed, and the engine agreed with the AI
 *   corrected       every step computed, the AI's stated answer disagreed, and
 *                   the computed value is what is shown
 *   unverified      a step the engine could not check, named and explained
 *
 * The third one is the whole point. It must look different from the first, or
 * the product is a chatbot with a green badge.
 *
 * House style: authFetch (api-helper.js), no framework, and every piece of
 * server text goes in through textContent. There is no interpolated innerHTML
 * in this file on purpose — see tests/unit/test_escape_html_attribute_safety.py
 * for why the repo cares.
 */
(function () {
  'use strict';

  var POLL_MS = 1500;
  var POLL_LIMIT = 80;  // ~2 minutes, then we stop and say so

  var file = null;
  var els = {};

  function showError(message) {
    els.error.textContent = message;
    els.error.hidden = false;
    els.error.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function clearError() { els.error.hidden = true; }

  function setProgress(fraction, label) {
    els.progress.hidden = false;
    els.progressLabel.hidden = false;
    els.progressBar.style.width = Math.round(fraction * 100) + '%';
    els.progressLabel.textContent = label;
  }

  function hideProgress() {
    els.progress.hidden = true;
    els.progressLabel.hidden = true;
  }

  /* ---------------------------------------------------------------- capture */

  function renderThumb() {
    els.thumbs.innerHTML = '';
    if (!file) {
      els.start.disabled = true;
      return;
    }
    var cell = document.createElement('div');
    cell.className = 'stu-thumb';
    var img = document.createElement('img');
    var url = URL.createObjectURL(file);
    img.onload = function () { URL.revokeObjectURL(url); };
    img.src = url;
    img.alt = 'The problem you photographed';
    cell.appendChild(img);
    els.thumbs.appendChild(cell);
    els.start.disabled = false;
  }

  async function fingerprint(f) {
    try {
      var buf = await f.arrayBuffer();
      var digest = await crypto.subtle.digest('SHA-256', buf);
      return Array.from(new Uint8Array(digest))
        .map(function (b) { return b.toString(16).padStart(2, '0'); })
        .join('');
    } catch (e) {
      return null;  // no secure context: we lose dedupe, not the upload
    }
  }

  async function jsonOrThrow(resp, fallback) {
    if (resp.ok) return resp.json();
    var body = {};
    try { body = await resp.json(); } catch (e) { /* empty body */ }
    throw new Error(body.error || fallback);
  }

  async function upload() {
    var created = await jsonOrThrow(
      await authFetch('/api/v1/student/sources', {
        method: 'POST',
        body: JSON.stringify({ mode: 'problem', kind: 'photos' })
      }),
      'Could not start this problem'
    );
    var sourceId = created.id;

    var signed = await jsonOrThrow(
      await authFetch('/api/v1/student/sources/' + sourceId + '/upload-url', {
        method: 'POST',
        body: JSON.stringify({ filename: '1_' + file.name })
      }),
      'Could not get an upload URL'
    );

    var put = await fetch(signed.upload.signedURL || signed.upload.signed_url, {
      method: 'PUT',
      headers: { 'Content-Type': signed.content_type },
      body: file
    });
    if (!put.ok) throw new Error('The photo did not upload. Try again.');

    await jsonOrThrow(
      await authFetch('/api/v1/student/sources/' + sourceId + '/pages', {
        method: 'POST',
        body: JSON.stringify({
          storage_path: signed.storage_path,
          page_no: 1,
          image_hash: await fingerprint(file)
        })
      }),
      'Could not register the photo'
    );

    return sourceId;
  }

  function wait(ms) {
    return new Promise(function (resolve) { setTimeout(resolve, ms); });
  }

  async function pollUntilDone(sourceId) {
    for (var i = 0; i < POLL_LIMIT; i++) {
      await wait(POLL_MS);
      var status = await jsonOrThrow(
        await authFetch('/api/v1/student/sources/' + sourceId + '/solve/status'),
        'Lost track of the solve'
      );
      if (status.status === 'done' && status.solution_id) return status.solution_id;
      if (status.status === 'failed') {
        throw new Error(status.error || 'The solve did not finish.');
      }
      setProgress(0.5 + Math.min(i / POLL_LIMIT, 0.45), 'Working through the problem…');
    }
    throw new Error('This is taking longer than expected. Check back in a minute.');
  }

  async function start() {
    clearError();
    els.start.disabled = true;
    try {
      setProgress(0.15, 'Uploading your photo…');
      var sourceId = await upload();

      setProgress(0.4, 'Reading the problem…');
      await jsonOrThrow(
        await authFetch('/api/v1/student/sources/' + sourceId + '/solve', { method: 'POST' }),
        'Could not start solving'
      );

      var solutionId = await pollUntilDone(sourceId);
      var solution = await jsonOrThrow(
        await authFetch('/api/v1/student/solutions/' + solutionId),
        'Could not load the solution'
      );

      hideProgress();
      render(solution);
    } catch (e) {
      hideProgress();
      showError(e.message || String(e));
      els.start.disabled = false;
    }
  }

  /* ----------------------------------------------------------------- render */

  function badgeFor(solution) {
    if (!solution.verified) {
      return { className: 'stu-pill stu-pill--warn', text: 'Not fully checked' };
    }
    if (solution.mismatch) {
      return { className: 'stu-pill stu-pill--info', text: 'Checked · AI corrected' };
    }
    return { className: 'stu-pill stu-pill--ok', text: 'Every step checked' };
  }

  function stepNode(step, index) {
    var li = document.createElement('li');
    li.className = 'stu-step';
    if (step.verified === false) li.classList.add('stu-step--unchecked');

    var explain = document.createElement('div');
    explain.className = 'stu-step__explain';
    explain.textContent = step.explain || '';
    li.appendChild(explain);

    if (step.expression) {
      var expr = document.createElement('div');
      expr.className = 'stu-step__expr stu-mono';
      expr.textContent = step.expression;
      li.appendChild(expr);
    }

    if (step.verified === true && step.result) {
      var result = document.createElement('div');
      result.className = 'stu-step__result stu-mono';
      result.textContent = '= ' + step.result;
      li.appendChild(result);
    } else if (step.verified === false) {
      var reason = document.createElement('div');
      reason.className = 'stu-step__reason';
      reason.textContent = step.reason
        ? 'Not checked — ' + step.reason
        : 'Not checked.';
      li.appendChild(reason);
    } else if (!step.expression) {
      var prose = document.createElement('div');
      prose.className = 'stu-step__reason stu-step__reason--prose';
      prose.textContent = 'Nothing to compute in this step.';
      li.appendChild(prose);
    }

    return li;
  }

  function render(solution) {
    var badge = badgeFor(solution);
    els.badge.className = badge.className;
    els.badge.textContent = badge.text;

    els.stepsCount.textContent =
      solution.steps_total
        ? solution.steps_verified + ' of ' + solution.steps_total + ' steps computed'
        : 'No computable steps';

    els.problem.textContent = solution.problem || 'Your problem';

    els.corrected.hidden = !(solution.verified && solution.mismatch);
    els.aiAnswer.textContent = solution.ai_answer || '';

    els.unverified.hidden = !!solution.verified;
    els.unverifiedReason.textContent = solution.unverified_reason || '';

    els.steps.innerHTML = '';
    (solution.steps || []).forEach(function (step, i) {
      els.steps.appendChild(stepNode(step, i));
    });

    els.answerCard.hidden = !solution.computed_answer;
    els.answer.textContent = solution.computed_answer || '';

    els.capture.hidden = true;
    els.result.hidden = false;
    els.recentWrap.hidden = true;
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  function recentNode(solution) {
    var card = document.createElement('a');
    card.className = 'stu-card stu-card--link';
    card.href = '/student/solve?solution=' + encodeURIComponent(solution.id);

    var row = document.createElement('div');
    row.className = 'stu-row';
    var badge = badgeFor(solution);
    var pill = document.createElement('span');
    pill.className = badge.className;
    pill.textContent = badge.text;
    row.appendChild(pill);
    card.appendChild(row);

    var title = document.createElement('div');
    title.className = 'stu-meta';
    title.style.marginTop = '0.4rem';
    title.textContent = solution.problem || 'A problem';
    card.appendChild(title);

    return card;
  }

  async function loadRecent() {
    try {
      var body = await jsonOrThrow(
        await authFetch('/api/v1/student/solutions?limit=10'),
        'Could not load earlier problems'
      );
      var list = body.solutions || [];
      if (!list.length) return;
      els.recent.innerHTML = '';
      list.forEach(function (s) { els.recent.appendChild(recentNode(s)); });
      els.recentWrap.hidden = false;
    } catch (e) {
      // A failure here must not block the capture screen, which is the
      // reason the student came to this page.
    }
  }

  async function openFromQuery() {
    var id = new URLSearchParams(window.location.search).get('solution');
    if (!id) return false;
    try {
      var solution = await jsonOrThrow(
        await authFetch('/api/v1/student/solutions/' + encodeURIComponent(id)),
        'Could not load that solution'
      );
      render(solution);
      return true;
    } catch (e) {
      showError(e.message || String(e));
      return false;
    }
  }

  /* ------------------------------------------------------------------ setup */

  document.addEventListener('DOMContentLoaded', async function () {
    els = {
      error: document.getElementById('stu-error'),
      capture: document.getElementById('solve-capture'),
      fileInput: document.getElementById('solve-file'),
      dropLabel: document.getElementById('solve-drop-label'),
      thumbs: document.getElementById('solve-thumbs'),
      start: document.getElementById('solve-start'),
      progress: document.getElementById('solve-progress'),
      progressBar: document.getElementById('solve-progress-bar'),
      progressLabel: document.getElementById('solve-progress-label'),
      result: document.getElementById('solve-result'),
      badge: document.getElementById('solve-badge'),
      stepsCount: document.getElementById('solve-steps-count'),
      problem: document.getElementById('solve-problem'),
      corrected: document.getElementById('solve-corrected'),
      aiAnswer: document.getElementById('solve-ai-answer'),
      unverified: document.getElementById('solve-unverified'),
      unverifiedReason: document.getElementById('solve-unverified-reason'),
      steps: document.getElementById('solve-steps'),
      answerCard: document.getElementById('solve-answer-card'),
      answer: document.getElementById('solve-answer'),
      again: document.getElementById('solve-again'),
      recentWrap: document.getElementById('solve-recent-wrap'),
      recent: document.getElementById('solve-recent')
    };

    els.fileInput.addEventListener('change', function () {
      var picked = (els.fileInput.files || [])[0] || null;
      if (picked && picked.size > 12 * 1024 * 1024) {
        showError('That photo is larger than 12MB. Take it again at a smaller size.');
        return;
      }
      clearError();
      file = picked;
      if (file) els.dropLabel.textContent = 'Retake the photo';
      renderThumb();
    });

    els.start.addEventListener('click', start);
    els.again.addEventListener('click', function () {
      window.location.href = '/student/solve';
    });

    if (await openFromQuery()) return;
    loadRecent();
  });
})();
