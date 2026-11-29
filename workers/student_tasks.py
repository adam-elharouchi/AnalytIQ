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
from core.student_db import SOURCE_STATUSES, student_cursor
from services.student import extract, job_errors, provider, usage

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
        "items_generated",
        "items_rejected",
        "rejected_samples",
        "page_ids",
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


def _log_ai_call(cur, user_id, job_id, meta, error=None):
    """Record one provider call in student_ai_logs.

    The table has been in the schema since migration 016 with nothing writing
    to it (gap audit G-4). It is worth filling rather than dropping for one
    reason: `student_jobs.provider` / `.model` record only the *last* model a
    job used, so a job that fell back shows the fallback and no trace that the
    primary failed. That is precisely the failure the fallback chain exists
    for, and without this row we cannot tell how often it happens.

    It deliberately does not carry tokens: `student_jobs.tokens_in` /
    `tokens_out` already total them per job, which is what D-007 needs to set
    the page limit, and duplicating them per call would be two numbers to
    disagree with each other.

    Never raises. A failure to write a log line must not fail a student's
    scan — the work is already done by the time this is called.
    """
    if not meta:
        return
    try:
        cur.execute(
            """INSERT INTO student_ai_logs
                   (user_id, job_id, prompt_version, provider, model, latency_ms, error)
               VALUES (%s, %s, %s, %s, %s, %s, %s)""",
            (
                user_id,
                job_id,
                (meta.get("prompt_version") or "")[:20] or None,
                meta.get("provider"),
                meta.get("model"),
                meta.get("latency_ms"),
                (str(error)[:2000] if error else None),
            ),
        )
    except Exception:  # pragma: no cover - logging must never break the job
        logger.warning("Could not write an ai_log row for job %s", job_id, exc_info=True)


def _set_source_status(cur, source_id, status):
    """Move a source to a new status, refusing one the database would reject.

    The guard is here because the alternative is a check_violation that aborts
    the transaction several frames away from the mistake — which is how Phase
    4b's 'solving' status reached production (migration 022).
    """
    if status not in SOURCE_STATUSES:
        raise ValueError(
            f"{status!r} is not a source status; add it to "
            f"core.student_db.SOURCE_STATUSES and write a migration"
        )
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
                _set_job(cur, job_id, status="queued", error="Retrying")
            raise self.retry(exc=exc, countdown=30 * (self.request.retries + 1))
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error=job_errors.SERVICE_DOWN, finished_at="NOW")
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": "provider unavailable"}

    except Exception as exc:
        logger.error("Extraction failed for source %s", source_id, exc_info=True)
        with student_cursor(user_id) as cur:
            _set_job(
                cur, job_id, status="failed", error=job_errors.SOMETHING_WRONG, finished_at="NOW"
            )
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
        _log_ai_call(
            cur,
            user_id,
            job_id,
            {"provider": used_provider, "model": used_model, "prompt_version": "extract_page.v1"},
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


# ---------------------------------------------------------------------------
# Generation (Phase 3)
# ---------------------------------------------------------------------------


def _load_pages_for_generation(cur, source_id):
    """Pages with their text, in order, shaped for the chunker."""
    cur.execute(
        """SELECT id, page_no, extracted_text, headings, user_edited, updated_at
             FROM student_source_pages
            WHERE source_id = %s AND extracted_text IS NOT NULL
         ORDER BY page_no""",
        (source_id,),
    )
    return [
        {
            "id": r[0],
            "page_no": r[1],
            "extracted_text": r[2],
            "headings": r[3] or [],
            "user_edited": r[4],
            "updated_at": r[5],
        }
        for r in cur.fetchall()
    ]


def _pages_edited_since_last_generation(cur, source_id, pages):
    """Pages the student corrected after the last successful generate run.

    Regeneration is scoped to these (Adam's call, 2026-11-24: edits do
    regenerate). Scoping keeps the cost proportional to the correction rather
    than to the size of the source.
    """
    cur.execute(
        """SELECT finished_at FROM student_jobs
            WHERE source_id = %s AND type = 'generate' AND status = 'done'
         ORDER BY finished_at DESC NULLS LAST LIMIT 1""",
        (source_id,),
    )
    row = cur.fetchone()
    if not row or not row[0]:
        return []  # never generated: this is a first run, not a regeneration
    last_run = row[0]
    return [
        p["id"]
        for p in pages
        if p["user_edited"] and p["updated_at"] and p["updated_at"] > last_run
    ]


def _protected_card_ids(cur, page_ids):
    """Cards that regeneration must not replace.

    Two kinds survive a regeneration:

      * ones the student edited themselves — replacing those would throw away
        their work to reinstate a model's wording;
      * ones with review history — a card someone has been reviewing for three
        weeks carries a schedule and a memory of it. There is no review state
        until Phase 4, but the rule goes in now: retrofitting it once people
        have streaks is how you lose their data.
    """
    if not page_ids:
        return set()
    cur.execute(
        """SELECT c.id
             FROM student_cards c
        LEFT JOIN student_card_state s ON s.card_id = c.id
            WHERE c.source_page_id = ANY(%s)
              AND (c.user_edited OR COALESCE(s.reps, 0) > 0)""",
        (list(page_ids),),
    )
    return {r[0] for r in cur.fetchall()}


def _store_items(cur, user_id, source_id, course_id, result):
    """Persist validated cards and exercises. Returns how many of each."""
    import json

    for card in result.cards:
        page_id = (card.get("page_ids") or [None])[0]
        cur.execute(
            """INSERT INTO student_cards
                   (user_id, course_id, source_id, source_page_id, type,
                    front, back, source_quote)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                user_id,
                course_id,
                source_id,
                page_id,
                card["type"],
                card["front"],
                card["back"],
                card["source_quote"],
            ),
        )

    for ex in result.exercises:
        page_id = (ex.get("page_ids") or [None])[0]
        cur.execute(
            """INSERT INTO student_exercises
                   (user_id, course_id, source_id, source_page_id, type, prompt,
                    options, correct_answer, tolerance, rubric, rubric_points,
                    explanation, source_quote)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (
                user_id,
                course_id,
                source_id,
                page_id,
                ex["type"],
                ex["prompt"],
                json.dumps(ex["options"]) if ex["options"] else None,
                ex["correct_answer"],
                ex["tolerance"],
                ex["rubric"],
                json.dumps(ex["rubric_points"]) if ex.get("rubric_points") else None,
                ex["explanation"],
                ex["source_quote"],
            ),
        )

    return len(result.cards), len(result.exercises)


@shared_task(bind=True, name="workers.student_tasks.generate_source", max_retries=2)
def generate_source(self, user_id, source_id, job_id, regenerate=False):
    """Turn a source's extracted text into grounded cards and exercises.

    With ``regenerate`` the run is scoped to the chunks overlapping pages the
    student has corrected since the last generation, and replaces only the
    items from those pages that are neither student-edited nor carrying review
    history. A first run covers everything.

    Like extraction, this never leaves a source stuck in ``generating``: every
    path ends at ``ready`` or ``failed`` with a reason the student can see.
    """
    import json

    from services.student import chunk as chunking
    from services.student import generate as generation

    logger.info("Generating for source %s (regenerate=%s, job %s)", source_id, regenerate, job_id)

    with student_cursor(user_id) as cur:
        _set_job(cur, job_id, status="running", started_at="NOW", celery_task_id=self.request.id)
        _set_source_status(cur, source_id, "generating")
        cur.execute("SELECT course_id FROM student_sources WHERE id = %s", (source_id,))
        row = cur.fetchone()
        if row is None:
            _set_job(cur, job_id, status="failed", error="Source not found", finished_at="NOW")
            return {"ok": False, "error": "source not found"}
        course_id = row[0]

        pages = _load_pages_for_generation(cur, source_id)
        if not pages:
            _set_job(
                cur,
                job_id,
                status="failed",
                error="No extracted text to generate from",
                finished_at="NOW",
            )
            _set_source_status(cur, source_id, "failed")
            return {"ok": False, "error": "no extracted text"}

        all_chunks = chunking.build_chunks(pages)
        if regenerate:
            stale = _pages_edited_since_last_generation(cur, source_id, pages)
            if not stale:
                _set_job(cur, job_id, status="done", finished_at="NOW")
                _set_source_status(cur, source_id, "ready")
                return {"ok": True, "skipped": "nothing edited since the last run"}
            chunks = chunking.chunks_for_pages(all_chunks, stale)
            scope_pages = sorted({pid for c in chunks for pid in c.page_ids})
            protected = _protected_card_ids(cur, scope_pages)
        else:
            chunks = all_chunks
            scope_pages = [p["id"] for p in pages]
            protected = set()

        _set_job(cur, job_id, page_ids=json.dumps(scope_pages))

    try:
        result = generation.generate_for_chunks(chunks)
    except Exception as exc:
        logger.error("Generation crashed for source %s", source_id, exc_info=True)
        with student_cursor(user_id) as cur:
            _set_job(
                cur, job_id, status="failed", error=job_errors.SOMETHING_WRONG, finished_at="NOW"
            )
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": str(exc)[:200]}

    # Every chunk failed: the source is intact, so this is retryable rather
    # than a dead end (spec §5.4 — a scan is never lost).
    if result.chunks_done == 0 and result.chunks_failed > 0:
        if self.request.retries < self.max_retries:
            with student_cursor(user_id) as cur:
                _set_job(cur, job_id, status="queued", error="Retrying")
            raise self.retry(countdown=30 * (self.request.retries + 1))
        with student_cursor(user_id) as cur:
            _set_job(
                cur,
                job_id,
                status="failed",
                error="Could not generate from any part of this source",
                finished_at="NOW",
            )
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": "all chunks failed"}

    with student_cursor(user_id) as cur:
        if regenerate and scope_pages:
            # Replace only what is safe to replace.
            if protected:
                cur.execute(
                    "DELETE FROM student_cards WHERE source_page_id = ANY(%s) AND NOT (id = ANY(%s))",
                    (scope_pages, list(protected)),
                )
            else:
                cur.execute(
                    "DELETE FROM student_cards WHERE source_page_id = ANY(%s)", (scope_pages,)
                )
            cur.execute(
                "DELETE FROM student_exercises WHERE source_page_id = ANY(%s) AND NOT user_edited",
                (scope_pages,),
            )

        cards_stored, exercises_stored = _store_items(cur, user_id, source_id, course_id, result)
        _set_job(
            cur,
            job_id,
            status="done",
            provider=result.provider,
            model=result.model,
            tokens_in=result.tokens_in,
            tokens_out=result.tokens_out,
            items_generated=cards_stored + exercises_stored,
            items_rejected=result.items_rejected,
            rejected_samples=json.dumps(result.rejected_samples()),
            finished_at="NOW",
        )
        _log_ai_call(
            cur,
            user_id,
            job_id,
            {
                "provider": result.provider,
                "model": result.model,
                "prompt_version": provider.GENERATE_PROMPT_VERSION,
            },
        )
        _set_source_status(cur, source_id, "ready")

    logger.info(
        "Source %s: stored %d card(s), %d exercise(s); %d rejected; %d chunk(s) failed",
        source_id,
        cards_stored,
        exercises_stored,
        result.items_rejected,
        result.chunks_failed,
    )
    return {
        "ok": True,
        "cards": cards_stored,
        "exercises": exercises_stored,
        "rejected": result.items_rejected,
        "chunks_failed": result.chunks_failed,
        "protected": len(protected),
    }


# ---------------------------------------------------------------------------
# Solve mode (spec §8.5, Phase 4b)
# ---------------------------------------------------------------------------


def _store_solution(cur, user_id, source_id, proposed, verdict):
    """Write one solution row. Returns its id.

    `proposed` is the model's response (problem text, prose answer); `verdict`
    is what services/student/solve.py computed. The split in the row mirrors
    the split in responsibility: `ai_answer` is what the model claimed,
    `computed_answer` is what the engine worked out, and the two are stored
    separately on purpose so a disagreement is a fact in the database rather
    than something resolved silently at write time.
    """
    import json

    cur.execute(
        "INSERT INTO student_solutions "
        "(user_id, source_id, problem_latex, steps, computed_answer, ai_answer, "
        " verified, method, mismatch_logged, steps_total, steps_verified, unverified_reason) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            user_id,
            source_id,
            proposed.get("problem_latex") or proposed.get("problem"),
            json.dumps(verdict["steps"]),
            verdict["computed_answer"],
            proposed.get("final_answer"),
            verdict["verified"],
            verdict["method"],
            verdict["mismatch"],
            verdict["steps_total"],
            verdict["steps_verified"],
            verdict["unverified_reason"],
        ),
    )
    return cur.fetchone()[0]


@shared_task(bind=True, name="workers.student_tasks.solve_problem", max_retries=2)
def solve_problem(self, user_id, source_id, job_id):
    """Read one problem from a photographed page and verify a solution for it.

    Same contract as extraction: **a photo is never lost.** Every failure path
    leaves the job either retryable or explicitly `failed` with a reason the
    student can read.

    Note what is *not* a failure here. A solution where the engine could not
    check every step still succeeds — it is stored with `verified = false` and
    a reason, and the job is `done`. Treating an unverified solution as an
    error would either hide it from the student or throw it away, and spec
    §8.5's whole point is that it comes back labelled instead.
    """
    from services.student import solve

    logger.info("Solving source %s for %s (job %s)", source_id, user_id, job_id)

    with student_cursor(user_id) as cur:
        _set_job(cur, job_id, status="running", started_at="NOW", celery_task_id=self.request.id)
        cur.execute(
            "SELECT id, storage_path FROM student_source_pages "
            "WHERE source_id = %s ORDER BY page_no LIMIT 1",
            (source_id,),
        )
        page = cur.fetchone()

    if not page or not page[1]:
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error="No page to solve", finished_at="NOW")
            _set_source_status(cur, source_id, "failed")
        return {"ok": False, "error": "no page"}

    storage_path = page[1]

    try:
        from core import storage
    except Exception as exc:  # pragma: no cover - import is always available
        raise RuntimeError(_STORAGE_IMPORT_ERROR) from exc

    try:
        image_bytes = storage.download_student_file(storage_path)
        if not image_bytes:
            raise RuntimeError("Could not read the uploaded photo from storage")

        with student_cursor(user_id) as cur:
            usage.check_allowance(cur, user_id, 1)

        proposed, meta = provider.solve_problem(image_bytes, _media_type_for(storage_path))

    except usage.UsageLimitExceeded as exc:
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error=str(exc), finished_at="NOW")
        return {"ok": False, "error": "limit reached"}

    except provider.ProviderUnavailable as exc:
        # Retryable: the photo is intact in storage, so nothing is lost.
        logger.error("Solve unavailable for source %s: %s", source_id, exc)
        if self.request.retries < self.max_retries:
            with student_cursor(user_id) as cur:
                _set_job(cur, job_id, status="queued", error="Retrying")
            raise self.retry(exc=exc, countdown=30 * (self.request.retries + 1))
        with student_cursor(user_id) as cur:
            _set_job(cur, job_id, status="failed", error=job_errors.SERVICE_DOWN, finished_at="NOW")
        return {"ok": False, "error": "provider unavailable"}

    except Exception as exc:
        logger.error("Solve failed for source %s", source_id, exc_info=True)
        with student_cursor(user_id) as cur:
            _set_job(
                cur, job_id, status="failed", error=job_errors.SOMETHING_WRONG, finished_at="NOW"
            )
        return {"ok": False, "error": str(exc)[:200]}

    # The model declined. That is an answer, not an error: a blurry photo does
    # not get sharper on a retry, so tell the student instead of burning the
    # retry budget.
    if proposed.get("cannot_solve") and not proposed.get("steps"):
        with student_cursor(user_id) as cur:
            _set_job(
                cur,
                job_id,
                status="failed",
                error=proposed["cannot_solve"][:500],
                provider=meta.get("provider"),
                model=meta.get("model"),
                tokens_in=meta.get("tokens_in") or 0,
                tokens_out=meta.get("tokens_out") or 0,
                finished_at="NOW",
            )
            usage.record_pages(cur, user_id, 1)
        return {"ok": False, "error": proposed["cannot_solve"][:200], "cannot_solve": True}

    # Everything above was about getting a well-shaped proposal. This is where
    # the numbers actually come from.
    verdict = solve.verify_solution(proposed.get("steps"), ai_answer=proposed.get("final_answer"))

    with student_cursor(user_id) as cur:
        solution_id = _store_solution(cur, user_id, source_id, proposed, verdict)
        usage.record_pages(cur, user_id, 1)
        _set_job(
            cur,
            job_id,
            status="done",
            provider=meta.get("provider"),
            model=meta.get("model"),
            tokens_in=meta.get("tokens_in") or 0,
            tokens_out=meta.get("tokens_out") or 0,
            items_generated=verdict["steps_verified"],
            items_rejected=verdict["steps_total"] - verdict["steps_verified"],
            finished_at="NOW",
        )
        _log_ai_call(cur, user_id, job_id, meta)
        _set_source_status(cur, source_id, "ready")

    if verdict["mismatch"]:
        # Worth a log line of its own: a run of these means the prompt is
        # letting the model do arithmetic it should be leaving to the engine.
        logger.warning(
            "Solution %s: model said %r, engine computed %r",
            solution_id,
            (proposed.get("final_answer") or "")[:80],
            (verdict["computed_answer"] or "")[:80],
        )

    logger.info(
        "Solved source %s: %d/%d steps verified, verified=%s",
        source_id,
        verdict["steps_verified"],
        verdict["steps_total"],
        verdict["verified"],
    )
    return {
        "ok": True,
        "solution_id": solution_id,
        "verified": verdict["verified"],
        "steps_verified": verdict["steps_verified"],
        "steps_total": verdict["steps_total"],
    }
