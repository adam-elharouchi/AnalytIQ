/* AnalytIQ Mobile — new scan.
 *
 * Creates a source, uploads each page straight to Supabase with a presigned
 * URL, registers it, then starts extraction. Uploading direct to storage keeps
 * ten photos off the Flask dyno entirely.
 *
 * House style: authFetch (api-helper.js) for the API, no framework.
 */
(function () {
  'use strict';

  var files = [];
  var titleEl, filesEl, thumbsEl, startEl, progressEl, barEl, labelEl, errorEl;

  function showError(message) {
    errorEl.textContent = message;
    errorEl.hidden = false;
    errorEl.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function clearError() { errorEl.hidden = true; }

  function setProgress(done, total, label) {
    progressEl.hidden = false;
    barEl.style.width = total ? Math.round((done / total) * 100) + '%' : '0%';
    labelEl.textContent = label;
  }

  function renderThumbs() {
    thumbsEl.innerHTML = '';
    files.forEach(function (file, i) {
      var cell = document.createElement('div');
      cell.className = 'stu-thumb';

      var num = document.createElement('span');
      num.className = 'stu-thumb__no';
      num.textContent = i + 1;
      cell.appendChild(num);

      if (file.type.indexOf('image/') === 0) {
        var img = document.createElement('img');
        // Revoked on load so a 50-page scan does not hold 50 blobs in memory.
        var url = URL.createObjectURL(file);
        img.onload = function () { URL.revokeObjectURL(url); };
        img.src = url;
        img.alt = 'Page ' + (i + 1);
        cell.appendChild(img);
      } else {
        var label = document.createElement('div');
        label.className = 'stu-meta';
        label.style.padding = '0.5rem';
        label.textContent = 'PDF';
        cell.appendChild(label);
      }
      thumbsEl.appendChild(cell);
    });
    startEl.disabled = files.length === 0;
  }

  /** SHA-256 of the file, matching services/student/extract.image_fingerprint,
   *  so an identical page the student already scanned is never read twice. */
  async function fingerprint(file) {
    try {
      var buf = await file.arrayBuffer();
      var digest = await crypto.subtle.digest('SHA-256', buf);
      return Array.from(new Uint8Array(digest))
        .map(function (b) { return b.toString(16).padStart(2, '0'); })
        .join('');
    } catch (e) {
      // crypto.subtle needs a secure context. Without it we simply lose the
      // dedupe saving; the upload itself still works.
      return null;
    }
  }

  async function createSource(kind) {
    var resp = await authFetch('/api/v1/student/sources', {
      method: 'POST',
      body: JSON.stringify({ title: titleEl.value.trim() || null, mode: 'page', kind: kind })
    });
    if (!resp.ok) throw new Error((await resp.json()).error || 'Could not start the scan');
    return (await resp.json()).id;
  }

  async function uploadPhoto(sourceId, file, pageNo) {
    var urlResp = await authFetch('/api/v1/student/sources/' + sourceId + '/upload-url', {
      method: 'POST',
      body: JSON.stringify({ filename: pageNo + '_' + file.name })
    });
    if (!urlResp.ok) throw new Error((await urlResp.json()).error || 'Could not get an upload URL');
    var data = await urlResp.json();

    // Straight to Supabase, not through our server.
    var put = await fetch(data.upload.signedURL || data.upload.signed_url, {
      method: 'PUT',
      headers: { 'Content-Type': data.content_type },
      body: file
    });
    if (!put.ok) throw new Error('Upload failed for page ' + pageNo);

    var hash = await fingerprint(file);
    var reg = await authFetch('/api/v1/student/sources/' + sourceId + '/pages', {
      method: 'POST',
      body: JSON.stringify({ storage_path: data.storage_path, page_no: pageNo, image_hash: hash })
    });
    if (!reg.ok) throw new Error((await reg.json()).error || 'Could not register page ' + pageNo);
  }

  async function uploadPdf(sourceId, file) {
    var form = new FormData();
    form.append('file', file);
    var resp = await authFetch('/api/v1/student/sources/' + sourceId + '/pdf', {
      method: 'POST', body: form, headers: {}
    });
    if (!resp.ok) throw new Error((await resp.json()).error || 'Could not upload that PDF');
  }

  async function start() {
    clearError();

    // Scanning needs a vision model, so it cannot work offline. Saying so
    // beats queueing the upload silently: the student would put the phone
    // away believing the scan was under way, and find nothing later.
    if (navigator.onLine === false) {
      showError('Scanning needs a connection — the pages are read by a model on the '
                + 'server. Your review cards still work offline.');
      return;
    }

    startEl.disabled = true;
    var pdf = files.find(function (f) { return f.type === 'application/pdf'; });

    try {
      var sourceId = await createSource(pdf ? 'pdf' : 'photos');

      if (pdf) {
        setProgress(0, 1, 'Uploading your PDF…');
        await uploadPdf(sourceId, pdf);
        setProgress(1, 1, 'Uploaded');
      } else {
        for (var i = 0; i < files.length; i++) {
          setProgress(i, files.length, 'Uploading page ' + (i + 1) + ' of ' + files.length + '…');
          await uploadPhoto(sourceId, files[i], i + 1);
        }
        setProgress(files.length, files.length, 'Uploaded');
      }

      var started = await authFetch('/api/v1/student/sources/' + sourceId + '/extract', { method: 'POST' });
      if (!started.ok) {
        var err = await started.json();
        // 429 is the daily page limit, which deserves its own wording rather
        // than a generic failure.
        throw new Error(err.error || 'Could not start reading the pages');
      }
      window.location.href = '/student/check?source=' + encodeURIComponent(sourceId);
    } catch (e) {
      showError(e.message || String(e));
      startEl.disabled = false;
    }
  }

  document.addEventListener('DOMContentLoaded', function () {
    titleEl = document.getElementById('scan-title');
    filesEl = document.getElementById('scan-files');
    thumbsEl = document.getElementById('scan-thumbs');
    startEl = document.getElementById('scan-start');
    progressEl = document.getElementById('scan-progress');
    barEl = document.getElementById('scan-progress-bar');
    labelEl = document.getElementById('scan-progress-label');
    errorEl = document.getElementById('stu-error');

    filesEl.addEventListener('change', function () {
      var picked = Array.prototype.slice.call(filesEl.files || []);
      var pdfs = picked.filter(function (f) { return f.type === 'application/pdf'; });
      if (pdfs.length && picked.length > 1) {
        showError('Upload a PDF on its own, or photos on their own — not both at once.');
        return;
      }
      if (picked.length > 50) {
        showError('That is more than 50 pages. Split it into a few scans.');
        return;
      }
      clearError();
      files = picked;
      renderThumbs();
    });

    startEl.addEventListener('click', start);
  });
})();
