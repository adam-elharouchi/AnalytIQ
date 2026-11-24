/* AnalytIQ Mobile — check the text (spec §9).
 *
 * Polls extraction progress, then shows each page's extracted text beside its
 * image so the student can correct it before anything is generated from it.
 * Saving marks the page user_edited, which clears its review flag.
 */
(function () {
  'use strict';

  var sourceId = new URLSearchParams(window.location.search).get('source');
  var pollTimer = null;
  var POLL_MS = 2000;

  var errorEl, processingEl, progressBar, progressLabel, failedEl, failedReason,
      retryEl, pagesEl, emptyEl;

  function showError(message) {
    errorEl.textContent = message;
    errorEl.hidden = false;
  }

  async function poll() {
    try {
      var resp = await authFetch('/api/v1/student/sources/' + sourceId + '/status');
      if (!resp.ok) throw new Error((await resp.json()).error || 'Could not check progress');
      var s = await resp.json();

      var done = s.pages_extracted || 0;
      var total = s.pages_total || 0;
      progressBar.style.width = total ? Math.round((done / total) * 100) + '%' : '0%';
      progressLabel.textContent = total
        ? 'Read ' + done + ' of ' + total + ' pages'
        : 'Starting…';

      if (s.source_status === 'failed' || (s.job && s.job.status === 'failed')) {
        stopPolling();
        processingEl.hidden = true;
        failedEl.hidden = false;
        failedReason.textContent = (s.job && s.job.error)
          ? s.job.error
          : 'Something went wrong while reading these pages. Your upload is safe.';
        return;
      }

      if (s.source_status === 'ready' || (total > 0 && done >= total)) {
        stopPolling();
        processingEl.hidden = true;
        await loadPages();
        return;
      }

      processingEl.hidden = false;
    } catch (e) {
      // A dropped poll is not a failed scan; keep trying and stay quiet.
      console.warn('progress poll failed', e);
    }
  }

  function stopPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  async function loadPages() {
    var resp = await authFetch('/api/v1/student/sources/' + sourceId);
    if (!resp.ok) { showError('Could not load those pages'); return; }
    var source = await resp.json();
    var pages = source.pages || [];

    if (!pages.length) { emptyEl.hidden = false; return; }

    pagesEl.innerHTML = '';
    pages.forEach(function (page) {
      var card = document.createElement('div');
      card.className = 'stu-card' + (page.needs_review ? ' stu-page--review' : '');

      var head = document.createElement('div');
      head.className = 'stu-row';

      var heading = document.createElement('span');
      heading.className = 'stu-card__title';
      heading.textContent = 'Page ' + page.page_no;
      head.appendChild(heading);

      var pill = document.createElement('span');
      if (page.needs_review) {
        pill.className = 'stu-pill stu-pill--warn';
        pill.textContent = 'Please check';
      } else if (page.user_edited) {
        pill.className = 'stu-pill stu-pill--info';
        pill.textContent = 'Edited';
      } else {
        pill.className = 'stu-pill stu-pill--ok';
        pill.textContent = 'Looks clear';
      }
      head.appendChild(pill);
      card.appendChild(head);

      var grid = document.createElement('div');
      grid.className = 'stu-page';
      grid.style.marginTop = '0.75rem';

      if (page.has_image) {
        var img = document.createElement('img');
        img.className = 'stu-page__image';
        img.alt = 'Page ' + page.page_no;
        img.loading = 'lazy';
        loadPageImage(page.id, img);
        grid.appendChild(img);
      }

      var area = document.createElement('textarea');
      area.className = 'stu-page__text';
      area.value = page.extracted_text || '';
      area.setAttribute('aria-label', 'Extracted text for page ' + page.page_no);
      grid.appendChild(area);
      card.appendChild(grid);

      var actions = document.createElement('div');
      actions.className = 'stu-row';
      actions.style.marginTop = '0.5rem';
      var status = document.createElement('span');
      status.className = 'stu-meta';
      var save = document.createElement('button');
      save.className = 'stu-btn stu-btn--ghost';
      save.textContent = 'Save page ' + page.page_no;
      save.addEventListener('click', function () {
        savePage(page.id, area.value, status, save);
      });
      actions.appendChild(status);
      actions.appendChild(save);
      card.appendChild(actions);

      pagesEl.appendChild(card);
    });
  }

  /** Page images are served behind a short-lived media token, so fetch one
   *  per page rather than linking the storage path directly. */
  async function loadPageImage(pageId, img) {
    try {
      var tok = await authFetch('/api/v1/student/pages/' + pageId + '/access-token');
      if (!tok.ok) return;
      var token = (await tok.json()).token;
      var urlResp = await fetch('/api/v1/student/pages/' + pageId + '/image?token=' + encodeURIComponent(token));
      if (!urlResp.ok) return;
      img.src = (await urlResp.json()).url;
    } catch (e) {
      console.warn('could not load page image', e);
    }
  }

  async function savePage(pageId, text, statusEl, button) {
    button.disabled = true;
    statusEl.textContent = 'Saving…';
    try {
      var resp = await authFetch('/api/v1/student/pages/' + pageId + '/text', {
        method: 'PUT',
        body: JSON.stringify({ extracted_text: text })
      });
      if (!resp.ok) throw new Error((await resp.json()).error || 'Could not save');
      statusEl.textContent = 'Saved';
    } catch (e) {
      statusEl.textContent = e.message || 'Could not save';
    } finally {
      button.disabled = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    errorEl = document.getElementById('stu-error');
    processingEl = document.getElementById('check-processing');
    progressBar = document.getElementById('check-progress-bar');
    progressLabel = document.getElementById('check-progress-label');
    failedEl = document.getElementById('check-failed');
    failedReason = document.getElementById('check-failed-reason');
    retryEl = document.getElementById('check-retry');
    pagesEl = document.getElementById('check-pages');
    emptyEl = document.getElementById('check-empty');

    if (!sourceId) { showError('No scan selected.'); return; }

    retryEl.addEventListener('click', async function () {
      retryEl.disabled = true;
      failedEl.hidden = true;
      try {
        var r = await authFetch('/api/v1/student/sources/' + sourceId + '/extract', { method: 'POST' });
        if (!r.ok) throw new Error((await r.json()).error || 'Could not retry');
        processingEl.hidden = false;
        pollTimer = setInterval(poll, POLL_MS);
      } catch (e) {
        failedEl.hidden = false;
        failedReason.textContent = e.message;
      } finally {
        retryEl.disabled = false;
      }
    });

    poll();
    pollTimer = setInterval(poll, POLL_MS);
  });
})();
