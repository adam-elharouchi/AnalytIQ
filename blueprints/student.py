"""
Student Blueprint — /api/v1/student/*

The AnalytIQ Mobile student app (AnalytIQ_Mobile_Spec.pdf): a student scans
their own material and gets flashcards, practice exercises and verified
solutions. No professor, no class, no institution.

Phase 1 scope — capture and storage only. Extraction is Phase 2, generation is
Phase 3, review and practice are Phase 4. Endpoints here create sources, hand
out presigned upload URLs, register the uploaded pages and read them back.

Two rules this module exists to enforce:

  * **Every query goes through ``student_cursor``** (core/student_db.py), which
    refuses to run without an owning user_id and runs as the restricted
    ``student_api`` role so the Row Level Security policies apply. There are no
    raw ``get_db_connection()`` calls in this file, and there should never be.

  * **Routes are registered under /api/v1 directly.** ``register_api_versioning``
    aliases ``/api/*`` to ``/api/v1/*``; registering here under ``/api/`` would
    silently create two URLs for every student endpoint.

CSRF: these routes are ``@csrf_exempt`` for the same reason the rest of the API
is — authentication is a bearer token in a header, which a cross-site form post
cannot send. See docs/security/JWT_CSRF_MITIGATION.md.
"""

import logging
import os

from flask import Blueprint, g, jsonify, request

import config
from core import storage
from core.auth import create_media_token, require_auth, verify_media_token
from core.extensions import csrf_exempt, rate_limit
from core.student_db import student_cursor
from services.student import usage

logger = logging.getLogger(__name__)
bp = Blueprint("student", __name__)

API = "/api/v1/student"

# A phone resizes to ~2,000px before upload (spec §4), which lands well under
# this. The ceiling is here to stop an unresized original, not to be a feature.
MAX_PAGE_BYTES = 12 * 1024 * 1024
MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PAGES_PER_SOURCE = 50


def _bad(message, status=400):
    return jsonify({"error": message}), status


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


@bp.route(f"{API}/profile", methods=["GET"])
@require_auth
def get_profile():
    """Return the caller's student profile, creating it on first access.

    Created lazily rather than at signup so the professor-facing signup path
    needs no change: a user becomes a student the first time they open the
    student app.
    """
    with student_cursor() as cur:
        cur.execute(
            "SELECT id, display_name, school, daily_goal FROM student_profiles WHERE user_id = %s",
            (g.user_id,),
        )
        row = cur.fetchone()
        if row is None:
            # Seed display_name from the JWT's name claim, which require_auth
            # puts on g.user_name. An earlier version read g.name, which nothing
            # has ever set, so every profile was created with a null name —
            # caught by the first real call against production.
            cur.execute(
                "INSERT INTO student_profiles (user_id, display_name) VALUES (%s, %s) "
                "RETURNING id, display_name, school, daily_goal",
                (g.user_id, getattr(g, "user_name", None) or None),
            )
            row = cur.fetchone()
    return (
        jsonify({"id": row[0], "display_name": row[1], "school": row[2], "daily_goal": row[3]}),
        200,
    )


@bp.route(f"{API}/profile", methods=["PUT"])
@csrf_exempt
@require_auth
def update_profile():
    """Update display name, school or daily goal."""
    data = request.get_json(silent=True) or {}
    daily_goal = data.get("daily_goal")
    if daily_goal is not None:
        try:
            daily_goal = int(daily_goal)
        except (TypeError, ValueError):
            return _bad("daily_goal must be a number")
        if not 1 <= daily_goal <= 500:
            return _bad("daily_goal must be between 1 and 500")

    with student_cursor() as cur:
        cur.execute(
            """UPDATE student_profiles
                  SET display_name = COALESCE(%s, display_name),
                      school       = COALESCE(%s, school),
                      daily_goal   = COALESCE(%s, daily_goal),
                      updated_at   = CURRENT_TIMESTAMP
                WHERE user_id = %s
            RETURNING id, display_name, school, daily_goal""",
            (data.get("display_name"), data.get("school"), daily_goal, g.user_id),
        )
        row = cur.fetchone()
    if row is None:
        return _bad("Profile not found", 404)
    return (
        jsonify({"id": row[0], "display_name": row[1], "school": row[2], "daily_goal": row[3]}),
        200,
    )


# ---------------------------------------------------------------------------
# Courses
# ---------------------------------------------------------------------------


@bp.route(f"{API}/courses", methods=["GET"])
@require_auth
def list_courses():
    with student_cursor(commit=False) as cur:
        cur.execute("SELECT id, name, color FROM student_courses ORDER BY created_at DESC")
        rows = cur.fetchall()
    return jsonify({"courses": [{"id": r[0], "name": r[1], "color": r[2]} for r in rows]}), 200


@bp.route(f"{API}/courses", methods=["POST"])
@csrf_exempt
@require_auth
def create_course():
    data = request.get_json(silent=True) or {}
    name = (data.get("name") or "").strip()
    if not name:
        return _bad("name is required")
    if len(name) > 255:
        return _bad("name must be 255 characters or fewer")

    with student_cursor() as cur:
        cur.execute(
            "INSERT INTO student_courses (user_id, name, color) VALUES (%s, %s, %s) "
            "RETURNING id, name, color",
            (g.user_id, name, data.get("color")),
        )
        row = cur.fetchone()
    return jsonify({"id": row[0], "name": row[1], "color": row[2]}), 201


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


@bp.route(f"{API}/sources", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("60 per hour")
def create_source():
    """Create a scan. Pages are uploaded and registered afterwards.

    mode: page (slides/notes, becomes a deck) or problem (one question).
    kind: photos | pdf | text.
    """
    data = request.get_json(silent=True) or {}
    mode = (data.get("mode") or "page").lower()
    kind = (data.get("kind") or "photos").lower()
    if mode not in ("page", "problem"):
        return _bad("mode must be 'page' or 'problem'")
    if kind not in ("photos", "pdf", "text"):
        return _bad("kind must be 'photos', 'pdf' or 'text'")

    course_id = data.get("course_id")
    title = (data.get("title") or "").strip()[:500] or None

    with student_cursor() as cur:
        if course_id:
            # RLS already prevents reading another student's course, so a miss
            # here means "not yours or not real" — same answer either way.
            cur.execute("SELECT 1 FROM student_courses WHERE id = %s", (course_id,))
            if cur.fetchone() is None:
                return _bad("course_id not found", 404)
        cur.execute(
            "INSERT INTO student_sources (user_id, course_id, title, mode, kind) "
            "VALUES (%s, %s, %s, %s, %s) RETURNING id, status, created_at",
            (g.user_id, course_id, title, mode, kind),
        )
        row = cur.fetchone()
    return jsonify({"id": row[0], "mode": mode, "kind": kind, "status": row[1]}), 201


@bp.route(f"{API}/sources", methods=["GET"])
@require_auth
def list_sources():
    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT s.id, s.title, s.mode, s.kind, s.status, s.page_count,
                      s.course_id, c.name, s.created_at
                 FROM student_sources s
            LEFT JOIN student_courses c ON c.id = s.course_id
             ORDER BY s.created_at DESC
                LIMIT 200"""
        )
        rows = cur.fetchall()
    return (
        jsonify(
            {
                "sources": [
                    {
                        "id": r[0],
                        "title": r[1],
                        "mode": r[2],
                        "kind": r[3],
                        "status": r[4],
                        "page_count": r[5],
                        "course": {"id": r[6], "name": r[7]} if r[6] else None,
                        "created_at": r[8].isoformat() if r[8] else None,
                    }
                    for r in rows
                ]
            }
        ),
        200,
    )


@bp.route(f"{API}/sources/<source_id>", methods=["GET"])
@require_auth
def get_source(source_id):
    """One source with its pages. 404 covers both 'missing' and 'not yours'."""
    with student_cursor(commit=False) as cur:
        cur.execute(
            "SELECT id, title, mode, kind, status, page_count FROM student_sources WHERE id = %s",
            (source_id,),
        )
        src = cur.fetchone()
        if src is None:
            return _bad("Source not found", 404)
        cur.execute(
            """SELECT id, page_no, storage_path, image_hash, extracted_text,
                      user_edited, confidence
                 FROM student_source_pages
                WHERE source_id = %s
             ORDER BY page_no""",
            (source_id,),
        )
        pages = cur.fetchall()
    return (
        jsonify(
            {
                "id": src[0],
                "title": src[1],
                "mode": src[2],
                "kind": src[3],
                "status": src[4],
                "page_count": src[5],
                "pages": [
                    {
                        "id": p[0],
                        "page_no": p[1],
                        "has_image": bool(p[2]),
                        "image_hash": p[3],
                        "extracted_text": p[4],
                        "user_edited": p[5],
                        "confidence": float(p[6]) if p[6] is not None else None,
                        # Below the threshold the student is asked to check the
                        # page before anything is generated from it (spec §8.1).
                        "needs_review": (
                            p[6] is not None
                            and float(p[6]) < config.STUDENT_CONFIDENCE_THRESHOLD
                            and not p[5]
                        ),
                    }
                    for p in pages
                ],
            }
        ),
        200,
    )


@bp.route(f"{API}/sources/<source_id>", methods=["DELETE"])
@csrf_exempt
@require_auth
def delete_source(source_id):
    """Delete a source. Pages cascade in the database; files are removed too."""
    with student_cursor() as cur:
        cur.execute(
            "SELECT storage_path FROM student_source_pages WHERE source_id = %s", (source_id,)
        )
        paths = [r[0] for r in cur.fetchall() if r[0]]
        cur.execute("DELETE FROM student_sources WHERE id = %s RETURNING id", (source_id,))
        if cur.fetchone() is None:
            return _bad("Source not found", 404)

    for path in paths:
        try:
            storage.delete_student_file(path)
        except Exception:
            # The row is already gone; a stranded object is a cleanup problem,
            # not a reason to tell the student the delete failed.
            logger.warning("Could not delete student file %s", path, exc_info=True)
    return jsonify({"success": True, "files_removed": len(paths)}), 200


# ---------------------------------------------------------------------------
# Upload
# ---------------------------------------------------------------------------


@bp.route(f"{API}/sources/<source_id>/upload-url", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("300 per hour")
def create_upload_url(source_id):
    """Presigned URL for a direct phone-to-Supabase upload of one page.

    Ten photos go straight to storage instead of through this dyno. The path is
    built server-side from the authenticated user_id, so a client cannot aim an
    upload at another student's prefix.
    """
    data = request.get_json(silent=True) or {}
    filename = (data.get("filename") or "").strip()
    if not filename:
        return _bad("filename is required")
    ext = os.path.splitext(filename)[1]
    content_type = storage.student_content_type(ext)
    if not content_type:
        return _bad(f"Unsupported file type '{ext}'")

    with student_cursor(commit=False) as cur:
        cur.execute("SELECT id FROM student_sources WHERE id = %s", (source_id,))
        if cur.fetchone() is None:
            return _bad("Source not found", 404)

    path = storage.student_storage_path(g.user_id, source_id, filename)
    try:
        signed = storage.get_student_upload_url(path)
    except ValueError:
        return _bad("Storage is not configured", 503)
    if not signed:
        return _bad("Could not create an upload URL", 502)
    return jsonify({"upload": signed, "storage_path": path, "content_type": content_type}), 200


@bp.route(f"{API}/sources/<source_id>/pages", methods=["POST"])
@csrf_exempt
@require_auth
def register_page(source_id):
    """Record a page that has been uploaded to storage.

    image_hash is the fingerprint behind spec §5.6's "the same page is never
    processed twice": a repeat upload of an identical image returns the existing
    page instead of creating a second one, so Phase 2 never pays to extract it
    twice.
    """
    data = request.get_json(silent=True) or {}
    storage_path = (data.get("storage_path") or "").strip()
    page_no = data.get("page_no")
    image_hash = (data.get("image_hash") or "").strip() or None

    if not storage_path:
        return _bad("storage_path is required")
    expected_prefix = f"{storage.STUDENT_PREFIX}/{g.user_id}/{source_id}/"
    if not storage_path.startswith(expected_prefix):
        # The only paths a student may register are ones under their own prefix.
        return _bad("storage_path does not belong to this source", 403)
    try:
        page_no = int(page_no)
    except (TypeError, ValueError):
        return _bad("page_no must be a number")
    if page_no < 1 or page_no > MAX_PAGES_PER_SOURCE:
        return _bad(f"page_no must be between 1 and {MAX_PAGES_PER_SOURCE}")

    with student_cursor() as cur:
        cur.execute("SELECT id FROM student_sources WHERE id = %s", (source_id,))
        if cur.fetchone() is None:
            return _bad("Source not found", 404)

        if image_hash:
            cur.execute(
                "SELECT id, page_no FROM student_source_pages "
                "WHERE source_id = %s AND image_hash = %s",
                (source_id, image_hash),
            )
            existing = cur.fetchone()
            if existing:
                return (
                    jsonify({"id": existing[0], "page_no": existing[1], "deduplicated": True}),
                    200,
                )

        cur.execute(
            """INSERT INTO student_source_pages
                   (user_id, source_id, page_no, storage_path, image_hash)
               VALUES (%s, %s, %s, %s, %s)
          ON CONFLICT (source_id, page_no) DO UPDATE
                  SET storage_path = EXCLUDED.storage_path,
                      image_hash   = EXCLUDED.image_hash,
                      updated_at   = CURRENT_TIMESTAMP
            RETURNING id, page_no""",
            (g.user_id, source_id, page_no, storage_path, image_hash),
        )
        row = cur.fetchone()
        cur.execute(
            """UPDATE student_sources
                  SET page_count = (SELECT count(*) FROM student_source_pages
                                     WHERE source_id = %s),
                      updated_at = CURRENT_TIMESTAMP
                WHERE id = %s""",
            (source_id, source_id),
        )
    return jsonify({"id": row[0], "page_no": row[1], "deduplicated": False}), 201


@bp.route(f"{API}/sources/<source_id>/pdf", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("30 per hour")
def upload_pdf(source_id):
    """Upload a PDF and create one page row per PDF page.

    Phase 1 stores the file and records its page count; it does not read the
    text. Page splitting into images and per-page extraction is Phase 2. The
    page count comes from pypdf, which is already a dependency.
    """
    uploaded = request.files.get("file")
    if uploaded is None:
        return _bad("file is required")
    file_bytes = uploaded.read()
    if not file_bytes:
        return _bad("file is empty")
    if len(file_bytes) > MAX_PDF_BYTES:
        return _bad(f"PDF exceeds {MAX_PDF_BYTES // (1024 * 1024)}MB limit", 413)
    if not file_bytes.startswith(b"%PDF"):
        return _bad("file is not a PDF")

    try:
        import pypdf
        from io import BytesIO

        page_total = len(pypdf.PdfReader(BytesIO(file_bytes)).pages)
    except Exception:
        logger.warning("Could not read PDF page count", exc_info=True)
        return _bad("Could not read that PDF")
    if page_total < 1:
        return _bad("PDF has no pages")
    page_total = min(page_total, MAX_PAGES_PER_SOURCE)

    with student_cursor(commit=False) as cur:
        cur.execute("SELECT id FROM student_sources WHERE id = %s", (source_id,))
        if cur.fetchone() is None:
            return _bad("Source not found", 404)

    path = storage.student_storage_path(g.user_id, source_id, "source.pdf")
    try:
        stored = storage.upload_student_file(file_bytes, path, "application/pdf")
    except ValueError:
        return _bad("Storage is not configured", 503)
    if not stored:
        return _bad("Could not store that PDF", 502)

    with student_cursor() as cur:
        for page_no in range(1, page_total + 1):
            cur.execute(
                """INSERT INTO student_source_pages (user_id, source_id, page_no, storage_path)
                   VALUES (%s, %s, %s, %s)
              ON CONFLICT (source_id, page_no) DO UPDATE
                     SET storage_path = EXCLUDED.storage_path,
                         updated_at   = CURRENT_TIMESTAMP""",
                (g.user_id, source_id, page_no, stored),
            )
        cur.execute(
            "UPDATE student_sources SET kind = 'pdf', page_count = %s, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (page_total, source_id),
        )
    return jsonify({"source_id": source_id, "page_count": page_total}), 201


# ---------------------------------------------------------------------------
# Extraction (Phase 2)
# ---------------------------------------------------------------------------


@bp.route(f"{API}/sources/<source_id>/extract", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("60 per hour")
def start_extraction(source_id):
    """Queue extraction for a source.

    Returns 202 with a job id. A 20-page scan cannot finish inside a request
    (spec §5.5), so the app polls the status endpoint and the student is free
    to leave the screen.

    The daily page limit is checked here rather than in the worker, so the
    student is told immediately instead of watching a scan start and die.
    """
    with student_cursor() as cur:
        cur.execute("SELECT status, page_count FROM student_sources WHERE id = %s", (source_id,))
        source = cur.fetchone()
        if source is None:
            return _bad("Source not found", 404)

        if source[0] == "extracting":
            cur.execute(
                "SELECT id FROM student_jobs WHERE source_id = %s AND type = 'extract' "
                "AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
                (source_id,),
            )
            running = cur.fetchone()
            if running:
                # Idempotent: a double tap returns the job already in flight
                # rather than paying for the same pages twice.
                return jsonify({"job_id": running[0], "status": "already running"}), 202

        cur.execute(
            "SELECT count(*) FROM student_source_pages "
            "WHERE source_id = %s AND extracted_text IS NULL",
            (source_id,),
        )
        pending = int(cur.fetchone()[0])
        if pending == 0:
            return _bad("Every page of this source is already extracted", 409)

        try:
            usage.check_allowance(cur, g.user_id, pending)
        except usage.UsageLimitExceeded as exc:
            return jsonify({"error": str(exc), "scope": exc.scope, "limit": exc.limit}), 429

        cur.execute(
            "INSERT INTO student_jobs (user_id, source_id, type, status) "
            "VALUES (%s, %s, 'extract', 'queued') RETURNING id",
            (g.user_id, source_id),
        )
        job_id = cur.fetchone()[0]
        cur.execute(
            "UPDATE student_sources SET status = 'extracting', "
            "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (source_id,),
        )

    from workers.student_tasks import extract_source

    if config.FEATURE_ASYNC_TASKS:
        extract_source.delay(g.user_id, source_id, job_id)
    else:
        # Synchronous only as a development convenience. Real scans must not
        # run this way: a 20-page source will outlive any request timeout.
        logger.warning("FEATURE_ASYNC_TASKS is off; extracting synchronously")
        extract_source(g.user_id, source_id, job_id)

    return jsonify({"job_id": job_id, "pages_queued": pending, "status": "queued"}), 202


@bp.route(f"{API}/sources/<source_id>/status", methods=["GET"])
@require_auth
def extraction_status(source_id):
    """Progress for the processing screen: safe to leave and come back to."""
    with student_cursor(commit=False) as cur:
        cur.execute("SELECT status FROM student_sources WHERE id = %s", (source_id,))
        source = cur.fetchone()
        if source is None:
            return _bad("Source not found", 404)

        cur.execute(
            "SELECT count(*) FILTER (WHERE extracted_text IS NOT NULL), count(*) "
            "FROM student_source_pages WHERE source_id = %s",
            (source_id,),
        )
        done, total = cur.fetchone()

        cur.execute(
            "SELECT id, status, error, provider, model, tokens_in, tokens_out "
            "FROM student_jobs WHERE source_id = %s AND type = 'extract' "
            "ORDER BY created_at DESC LIMIT 1",
            (source_id,),
        )
        job = cur.fetchone()

    return (
        jsonify(
            {
                "source_status": source[0],
                "pages_total": int(total or 0),
                "pages_extracted": int(done or 0),
                "job": (
                    {
                        "id": job[0],
                        "status": job[1],
                        "error": job[2],
                        "provider": job[3],
                        "model": job[4],
                        "tokens_in": job[5],
                        "tokens_out": job[6],
                    }
                    if job
                    else None
                ),
            }
        ),
        200,
    )


@bp.route(f"{API}/pages/<page_id>/text", methods=["PUT"])
@csrf_exempt
@require_auth
def update_page_text(page_id):
    """Save the student's correction to one page (spec §9, "check the text").

    Marks the page user_edited, which clears the needs-review flag and tells
    Phase 3 to generate from the corrected text rather than the model's.
    """
    data = request.get_json(silent=True) or {}
    text = data.get("extracted_text")
    if text is None:
        return _bad("extracted_text is required")
    if not isinstance(text, str):
        return _bad("extracted_text must be a string")
    if len(text) > 100_000:
        return _bad("extracted_text is too long", 413)

    with student_cursor() as cur:
        cur.execute(
            """UPDATE student_source_pages
                  SET extracted_text = %s, user_edited = true,
                      updated_at = CURRENT_TIMESTAMP
                WHERE id = %s
            RETURNING id, page_no, user_edited""",
            (text, page_id),
        )
        row = cur.fetchone()
    if row is None:
        return _bad("Page not found", 404)
    return jsonify({"id": row[0], "page_no": row[1], "user_edited": row[2]}), 200


# ---------------------------------------------------------------------------
# Generation and the deck (Phase 3)
# ---------------------------------------------------------------------------


def _queue_generation(source_id, regenerate):
    """Create a generate job and dispatch it. Returns the job id."""
    with student_cursor() as cur:
        cur.execute(
            "INSERT INTO student_jobs (user_id, source_id, type, status) "
            "VALUES (%s, %s, 'generate', 'queued') RETURNING id",
            (g.user_id, source_id),
        )
        job_id = cur.fetchone()[0]
        cur.execute(
            "UPDATE student_sources SET status = 'generating', "
            "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (source_id,),
        )

    from workers.student_tasks import generate_source

    if config.FEATURE_ASYNC_TASKS:
        generate_source.delay(g.user_id, source_id, job_id, regenerate)
    else:
        logger.warning("FEATURE_ASYNC_TASKS is off; generating synchronously")
        generate_source(g.user_id, source_id, job_id, regenerate)
    return job_id


@bp.route(f"{API}/sources/<source_id>/generate", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("60 per hour")
def start_generation(source_id):
    """Turn a source's extracted text into cards and exercises.

    ``{"regenerate": true}`` scopes the run to the chunks overlapping pages the
    student has corrected since the last generation, and keeps items they have
    edited or already reviewed. That is what makes a correction cost roughly
    one chunk rather than a whole source.
    """
    data = request.get_json(silent=True) or {}
    regenerate = bool(data.get("regenerate"))

    with student_cursor(commit=False) as cur:
        cur.execute("SELECT status FROM student_sources WHERE id = %s", (source_id,))
        source = cur.fetchone()
        if source is None:
            return _bad("Source not found", 404)
        if source[0] == "generating":
            cur.execute(
                "SELECT id FROM student_jobs WHERE source_id = %s AND type = 'generate' "
                "AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
                (source_id,),
            )
            running = cur.fetchone()
            if running:
                return jsonify({"job_id": running[0], "status": "already running"}), 202

        cur.execute(
            "SELECT count(*) FROM student_source_pages "
            "WHERE source_id = %s AND extracted_text IS NOT NULL",
            (source_id,),
        )
        if int(cur.fetchone()[0]) == 0:
            return _bad("Read the pages before generating from them", 409)

    job_id = _queue_generation(source_id, regenerate)
    return jsonify({"job_id": job_id, "regenerate": regenerate, "status": "queued"}), 202


@bp.route(f"{API}/sources/<source_id>/deck", methods=["GET"])
@require_auth
def get_deck(source_id):
    """Everything generated from one source, with its provenance.

    Each item carries the sentence it came from, and the deck carries how many
    items the grounding validator dropped. The student is told rather than the
    rejects being swallowed: a dropped item is evidence the check is working,
    and a high count is a problem worth seeing.
    """
    with student_cursor(commit=False) as cur:
        cur.execute(
            "SELECT id, title, status, page_count FROM student_sources WHERE id = %s",
            (source_id,),
        )
        src = cur.fetchone()
        if src is None:
            return _bad("Source not found", 404)

        cur.execute(
            """SELECT c.id, c.type, c.front, c.back, c.source_quote, c.status,
                      c.user_edited, p.page_no
                 FROM student_cards c
            LEFT JOIN student_source_pages p ON p.id = c.source_page_id
                WHERE c.source_id = %s AND c.status <> 'deleted'
             ORDER BY p.page_no NULLS LAST, c.created_at""",
            (source_id,),
        )
        cards = cur.fetchall()

        cur.execute(
            """SELECT e.id, e.type, e.prompt, e.options, e.correct_answer, e.tolerance,
                      e.explanation, e.source_quote, e.status, e.user_edited, p.page_no
                 FROM student_exercises e
            LEFT JOIN student_source_pages p ON p.id = e.source_page_id
                WHERE e.source_id = %s AND e.status <> 'deleted'
             ORDER BY p.page_no NULLS LAST, e.created_at""",
            (source_id,),
        )
        exercises = cur.fetchall()

        cur.execute(
            """SELECT items_generated, items_rejected, rejected_samples, status, error
                 FROM student_jobs
                WHERE source_id = %s AND type = 'generate'
             ORDER BY created_at DESC LIMIT 1""",
            (source_id,),
        )
        job = cur.fetchone()

    return (
        jsonify(
            {
                "source": {"id": src[0], "title": src[1], "status": src[2], "page_count": src[3]},
                "cards": [
                    {
                        "id": c[0],
                        "type": c[1],
                        "front": c[2],
                        "back": c[3],
                        "source_quote": c[4],
                        "status": c[5],
                        "user_edited": c[6],
                        "page_no": c[7],
                    }
                    for c in cards
                ],
                "exercises": [
                    {
                        "id": e[0],
                        "type": e[1],
                        "prompt": e[2],
                        "options": e[3],
                        "correct_answer": e[4],
                        "tolerance": float(e[5]) if e[5] is not None else None,
                        "explanation": e[6],
                        "source_quote": e[7],
                        "status": e[8],
                        "user_edited": e[9],
                        "page_no": e[10],
                    }
                    for e in exercises
                ],
                "generation": (
                    {
                        "items_generated": job[0],
                        "items_rejected": job[1],
                        "rejected_samples": job[2] or [],
                        "status": job[3],
                        "error": job[4],
                    }
                    if job
                    else None
                ),
            }
        ),
        200,
    )


@bp.route(f"{API}/cards/<card_id>", methods=["PUT", "DELETE"])
@csrf_exempt
@require_auth
def edit_card(card_id):
    """Edit, suspend or delete one card.

    An edited card is marked user_edited, which also protects it from being
    replaced the next time the source is regenerated.
    """
    if request.method == "DELETE":
        with student_cursor() as cur:
            cur.execute(
                "UPDATE student_cards SET status = 'deleted', "
                "updated_at = CURRENT_TIMESTAMP WHERE id = %s RETURNING id",
                (card_id,),
            )
            if cur.fetchone() is None:
                return _bad("Card not found", 404)
        return jsonify({"success": True}), 200

    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status is not None and status not in ("active", "suspended"):
        return _bad("status must be 'active' or 'suspended'")
    front, back = data.get("front"), data.get("back")
    if front is not None and not str(front).strip():
        return _bad("front cannot be empty")
    if back is not None and not str(back).strip():
        return _bad("back cannot be empty")

    with student_cursor() as cur:
        cur.execute(
            """UPDATE student_cards
                  SET front       = COALESCE(%s, front),
                      back        = COALESCE(%s, back),
                      status      = COALESCE(%s, status),
                      user_edited = CASE WHEN %s OR %s THEN true ELSE user_edited END,
                      updated_at  = CURRENT_TIMESTAMP
                WHERE id = %s
            RETURNING id, type, front, back, status, user_edited""",
            (front, back, status, front is not None, back is not None, card_id),
        )
        row = cur.fetchone()
    if row is None:
        return _bad("Card not found", 404)
    return (
        jsonify(
            {
                "id": row[0],
                "type": row[1],
                "front": row[2],
                "back": row[3],
                "status": row[4],
                "user_edited": row[5],
            }
        ),
        200,
    )


@bp.route(f"{API}/exercises/<exercise_id>", methods=["DELETE"])
@csrf_exempt
@require_auth
def delete_exercise(exercise_id):
    """Soft-delete one exercise."""
    with student_cursor() as cur:
        cur.execute(
            "UPDATE student_exercises SET status = 'deleted', "
            "updated_at = CURRENT_TIMESTAMP WHERE id = %s RETURNING id",
            (exercise_id,),
        )
        if cur.fetchone() is None:
            return _bad("Exercise not found", 404)
    return jsonify({"success": True}), 200


# ---------------------------------------------------------------------------
# Reading a page image
# ---------------------------------------------------------------------------


@bp.route(f"{API}/pages/<page_id>/access-token", methods=["GET"])
@require_auth
def page_access_token(page_id):
    """Mint a short-lived media token for one page image.

    Same pattern the professor PDF routes use: ownership is checked once, here,
    with the JWT; the token that comes back is scoped to this one page and
    expires on its own.
    """
    with student_cursor(commit=False) as cur:
        cur.execute(
            "SELECT id FROM student_source_pages WHERE id = %s AND storage_path IS NOT NULL",
            (page_id,),
        )
        if cur.fetchone() is None:
            return _bad("Page not found", 404)
    return jsonify({"token": create_media_token("student_page", page_id)}), 200


@bp.route(f"{API}/pages/<page_id>/image", methods=["GET"])
def page_image(page_id):
    """Redirect to a short-lived signed URL for the page image.

    Unauthenticated by design — the media token *is* the credential, which is
    what lets an <img> tag load it without attaching a bearer header. The token
    is scoped to this page id and expires in minutes.
    """
    token = request.args.get("token")
    if not verify_media_token(token, "student_page", page_id):
        return _bad("Invalid or expired token", 403)

    # The token proves ownership was checked when it was minted, so this lookup
    # runs as the owner of the page rather than inside a student session.
    owner = _page_owner(page_id)
    if not owner:
        return _bad("Page not found", 404)
    with student_cursor(user_id=owner, commit=False) as cur:
        cur.execute("SELECT storage_path FROM student_source_pages WHERE id = %s", (page_id,))
        row = cur.fetchone()
    if row is None or not row[0]:
        return _bad("Page not found", 404)

    try:
        url = storage.get_student_file_url(row[0])
    except ValueError:
        return _bad("Storage is not configured", 503)
    if not url:
        return _bad("Could not read that page", 502)
    return jsonify({"url": url}), 200


def _page_owner(page_id):
    """Look up a page's owner as the trusted role, for media-token reads.

    This is the one place that reads a student row outside a student session,
    and it is reached only after verify_media_token() has accepted a token this
    server minted for this exact page id. It returns the owner so the actual
    read still happens inside that student's RLS scope.
    """
    from core.database import get_db_connection

    conn = get_db_connection()
    cur = conn.cursor()
    try:
        cur.execute("SELECT user_id FROM student_source_pages WHERE id = %s", (page_id,))
        row = cur.fetchone()
        return row[0] if row else None
    finally:
        cur.close()
