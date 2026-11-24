"""
Background extraction for AnalytIQ Mobile (spec §5.5, Phase 2).

A 20-page scan cannot run inside a request, so extraction is a Celery job with
a status the app polls. The student can leave the screen and come back to a
finished deck.

Kept in its own module and its own queue rather than added to workers/tasks.py:
the student pipeline and the professor pipeline have different shapes and
different failure modes, and a backlog of student scans should not sit behind
professor work in the same queue.

The contract that matters (spec §5.4): **a scan is never lost.** Every failure
path here leaves the source either retryable or explicitly `failed` with a
reason the student can see — never stuck in `extracting` forever, which is the
one outcome the required test in spec §12 names.
"""

import logging

from celery import shared_task

import config
from core.student_db import student_cursor
from services.student import extract, provider, usage

logger = logging.getLogger(__name__)

# Imported lazily inside the task so the module can be imported (and tested)
# without a Supabase client configured.
_STORAGE_IMPORT_ERROR = "Storage is not configured"


def _set_job(cur, job_id, **fields):
    """Patch a student_jobs row. Only the columns given are touched."""
    if not fields:
        return
    allowed = {
        "status",
        "provider",
        "model",
        "tokens_in",
        "tokens_out",
        "error",
        "started_at",
        "finished_at",
        "celery_task_id",
    }
    sets, values = [], []
    for key, value in fields.items():
        if key not in allowed:
            continue
        if value == "NOW":
            sets.append(f"{key} = CURRENT_TIMESTAMP")
            continue
        sets.append(f"{key} = %s")
        values.append(value)
    if not sets:
        return
    sets.append("updated_at = CURRENT_TIMESTAMP")
    values.append(job_id)
    cur.execute(f"UPDATE student_jobs SET {', '.join(sets)} WHERE id = %s", values)  # nosec B608


def _set_source_status(cur, source_id, status):
    cur.execute(
        "UPDATE student_sources SET status = %s, updated_at = CURRENT_TIMESTAMP WHERE id = %s",
        (status, source_id),
    )


def _cached_extraction(cur, image_hash):
    """Return a previous extraction of the identical image, if there is one.

    Spec §5.6: the same page is never processed twice. Scoped by RLS to this
    student, so one student's corrections never leak into another's deck even
    when both scanned the same textbook page.
    """
    if not image_hash:
        return None
    cur.execute(
        """SELECT extracted_text, headings, formulas, tables, diagram_notes, confidence
             FROM student_source_pages
            WHERE image_hash = %s AND extracted_text IS NOT NULL
            ORDER BY updated_at DESC
            LIMIT 1""",
        (image_hash,),
    )
    row = cur.fetchone()
    if not row:
        return None
    return {
        "page_text": row[0] or "",
        "headings": row[1] or [],
        "formulas": row[2] or [],
        "tables": row[3] or [],
        "diagram_notes": row[4] or "",
        "confidence": float(row[5]) if row[5] is not None else 0.0,
    }


def _write_page(cur, page_id, fields):
    import json

    cur.execute(
        """UPDATE student_source_pages
              SET extracted_text = %s,
                  headings       = %s,
                  formulas       = %s,
                  tables         = %s,
                  diagram_notes  = %s,
                  confidence     = %s,
                  updated_at     = CURRENT_TIMESTAMP
            WHERE id = %s""",
        (
            fields["page_text"],
            json.dumps(fields["headings"]),
            json.dumps(fields["formulas"]),
            json.dumps(fields["tables"]),
            fields["diagram_notes"],
            fields["confidence"],
            page_id,
        ),
    )


@shared_task(bind=True, name="workers.student_tasks.extract_source", max_retries=2)
def extract_source(self, user_id, source_id, job_id):
    """Extract every page of one source.

    Args:
        user_id: the owning student. Passed explicitly because a worker has no
            request context, and core/student_db refuses to run without one.
        source_id: the source to extract.
        job_id: the student_jobs row to report progress on.

    Never raises past the retry budget: the final failure is recorded on the
    job and the source, so the app can show it and the student can retry.
    """
    logger.info("Extracting source %s for %s (job %s)", source_id, user_id, job_id)

    with student_cursor(user_id) as cur:
        _set_job(cur, job_id, status="running", started_at="NOW", celery_task_id=self.request.id)
        _set_source_status(cur, source_id, "extracting")
        cur.execute("SELECT kind, page_count FROM student_sources WHERE id = %s", (source_id,))
        source = cur.fetchone()
        if not source:
            _set_job(cur, job_id, status="failed", error="Source not found", finished_at="NOW")
            return {"ok": False, "error": "source not found"}
        kind, page_count = source[0], source[1]

        cur.execute(
            "SELECT id, page_no, storage_path, image_hash, extracted_text "
            "FROM student_source_pages WHERE source_id = %s ORDER BY page_no",
            (source_id,),
        )
        pages = cur.fetchall()

    if not pages:
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error="No pages to extract", finished_at="NOW")
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": "no pages"}

    try:
        from core import storage
    except Exception as exc:  # pragma: no cover - import is always available
        raise RuntimeError(_STORAGE_IMPORT_ERROR) from exc

    tokens_in = tokens_out = 0
    used_provider = used_model = None
    extracted_count = 0

    try:
        if kind == "pdf":
            pdf_bytes = storage.download_student_file(pages[0][2])
            if not pdf_bytes:
                raise RuntimeError("Could not read the uploaded PDF from storage")
            fields_list, meta = extract.extract_pdf_source(pdf_bytes, page_count or len(pages))
            used_provider, used_model = meta.get("provider"), meta.get("model")
            tokens_in += meta.get("tokens_in") or 0
            tokens_out += meta.get("tokens_out") or 0
            with student_cursor(user_id) as cur:
                for page_row, fields in zip(pages, fields_list):
                    _write_page(cur, page_row[0], fields)
                    extracted_count += 1
                usage.record_pages(cur, user_id, extracted_count)
        else:
            for page_row in pages:
                page_id, _page_no, storage_path, image_hash, existing = page_row
                if existing:
                    continue  # already extracted; a re-run must not pay twice
                if not storage_path:
                    continue

                with student_cursor(user_id) as cur:
                    cached = _cached_extraction(cur, image_hash)
                if cached:
                    logger.info("Page %s served from an identical earlier scan", page_id)
                    with student_cursor(user_id) as cur:
                        _write_page(cur, page_id, cached)
                    continue

                image_bytes = storage.download_student_file(storage_path)
                if not image_bytes:
                    logger.warning("Page %s has no readable file; skipping", page_id)
                    continue

                media_type = _media_type_for(storage_path)
                fields, meta = extract.extract_image_page(image_bytes, media_type)
                used_provider, used_model = meta.get("provider"), meta.get("model")
                tokens_in += meta.get("tokens_in") or 0
                tokens_out += meta.get("tokens_out") or 0

                with student_cursor(user_id) as cur:
                    _write_page(cur, page_id, fields)
                    usage.record_pages(cur, user_id, 1)
                extracted_count += 1

    except provider.ProviderUnavailable as exc:
        # Every model failed. Retryable: the upload is intact, so the scan is
        # not lost — spec §5.4.
        logger.error("Extraction unavailable for source %s: %s", source_id, exc)
        if self.request.retries < self.max_retries:
            with student_cursor(user_id) as cur:
                _set_job(cur, job_id, status="queued", error=f"Retrying: {exc}")
            raise self.retry(exc=exc, countdown=30 * (self.request.retries + 1))
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error=str(exc), finished_at="NOW")
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": "provider unavailable"}

    except Exception as exc:
        logger.error("Extraction failed for source %s", source_id, exc_info=True)
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error=str(exc)[:500], finished_at="NOW")
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": str(exc)[:200]}

    with student_cursor(user_id) as cur:
        _set_job(
            cur,
            job_id,
            status="done",
            provider=used_provider,
            model=used_model,
            tokens_in=tokens_in,
            tokens_out=tokens_out,
            finished_at="NOW",
        )
        # Phase 3 will insert 'generating' between these two.
        _set_source_status(cur, source_id, "ready")

    logger.info(
        "Extracted source %s: %d pages, %s/%s, %s in / %s out tokens",
        source_id,
        extracted_count,
        used_provider,
        used_model,
        tokens_in,
        tokens_out,
    )
    return {
        "ok": True,
        "pages": extracted_count,
        "provider": used_provider,
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
    }


def _media_type_for(storage_path):
    """Content type from the stored filename, defaulting to JPEG."""
    import os

    from core import storage as storage_mod

    ext = os.path.splitext(storage_path or "")[1]
    return storage_mod.student_content_type(ext) or "image/jpeg"


def confidence_threshold():
    """Exposed so the API and the UI agree on what 'needs checking' means."""
    return config.STUDENT_CONFIDENCE_THRESHOLD
