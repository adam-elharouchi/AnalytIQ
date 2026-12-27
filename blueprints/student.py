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

import datetime
import logging
import os
import re

import psycopg2
from flask import Blueprint, Response, g, jsonify, request

import config
from core import storage
from core.auth import create_media_token, require_auth, verify_media_token
from core.extensions import csrf_exempt, rate_limit
from core.student_db import student_cursor
from services.student import grading, job_errors, scheduling, thumbs, usage

logger = logging.getLogger(__name__)
bp = Blueprint("student", __name__)

API = "/api/v1/student"

# A phone resizes to ~2,000px before upload (spec §4), which lands well under
# this. The ceiling is here to stop an unresized original, not to be a feature.
MAX_PAGE_BYTES = 12 * 1024 * 1024
MAX_PDF_BYTES = 50 * 1024 * 1024
MAX_PAGES_PER_SOURCE = 50

# A job still "queued" this long after it was created never reached a worker
# (the hand-off failed, or no worker was running). Without this a retry would
# keep answering "already running" for a job that will never run (D-060).
JOB_LOST_AFTER_MINUTES = 15
LOST_JOB_ERROR = "This job never started. It was retried."
QUEUE_DOWN_ERROR = (
    "Reading and card-making aren't available right now. Your pages are saved; "
    "try again in a few minutes."
)


def _job_in_flight(cur, source_id, job_type):
    """The job already working on this source, or None.

    A double tap joins the job in flight rather than paying twice. A job left
    "queued" past JOB_LOST_AFTER_MINUTES is marked failed and ignored, so the
    student can retry it.
    """
    cur.execute(
        "SELECT id, status, "
        "created_at < CURRENT_TIMESTAMP - make_interval(mins => %s) "
        "FROM student_jobs WHERE source_id = %s AND type = %s "
        "AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1",
        (JOB_LOST_AFTER_MINUTES, source_id, job_type),
    )
    row = cur.fetchone()
    if row is None:
        return None
    job_id, status, lost = row
    if status == "queued" and lost:
        cur.execute(
            "UPDATE student_jobs SET status = 'failed', error = %s, "
            "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
            "WHERE id = %s AND status = 'queued'",
            (LOST_JOB_ERROR, job_id),
        )
        return None
    return job_id


#: True for a job that is still "queued" past JOB_LOST_AFTER_MINUTES: it never
#: reached a worker, and a retry will write it off (_job_in_flight). The status
#: routes report it so the app can offer Try again instead of waiting forever.
#: Takes JOB_LOST_AFTER_MINUTES as its one parameter.
_STALLED_SQL = "(status = 'queued' AND created_at < CURRENT_TIMESTAMP - make_interval(mins => %s))"


def _dispatch(task, source_id, job_id, restore_status, *extra):
    """Hand a job to the worker. Returns False if it could not be queued.

    The job row is committed before this runs, so a failed hand-off used to
    leave the job "queued" and the source stuck mid-status forever. Now the
    job is marked failed and the source goes back to the status it had, so
    the student sees a clear message and can simply try again (D-060).
    """
    if not config.FEATURE_ASYNC_TASKS:
        # Synchronous only as a development convenience: a 20-page source
        # will outlive any request timeout.
        logger.warning("FEATURE_ASYNC_TASKS is off; running %s inline", task.name)
        task(g.user_id, source_id, job_id, *extra)
        return True
    try:
        task.delay(g.user_id, source_id, job_id, *extra)
        return True
    except Exception:
        logger.error("Could not queue %s for source %s", task.name, source_id, exc_info=True)
        with student_cursor() as cur:
            cur.execute(
                "UPDATE student_jobs SET status = 'failed', error = %s, "
                "finished_at = CURRENT_TIMESTAMP, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = %s",
                (QUEUE_DOWN_ERROR, job_id),
            )
            cur.execute(
                "UPDATE student_sources SET status = %s, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = %s",
                (restore_status, source_id),
            )
        return False


def _queue_down():
    return jsonify({"error": QUEUE_DOWN_ERROR, "code": "queue_unavailable"}), 503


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
    """Every scan, newest first — what the Decks screen is built from.

    The counts are what make the list worth looking at: "12 pages" says
    nothing about whether a scan produced anything, and a source that
    extracted but generated nothing is the case a student most needs to see.
    They are correlated subqueries rather than joins so that a source with no
    cards still appears, with a zero, instead of dropping out of the list.
    """
    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT s.id, s.title, s.mode, s.kind, s.status, s.page_count,
                      s.course_id, c.name, s.created_at,
                      (SELECT count(*) FROM student_cards k
                        WHERE k.source_id = s.id AND k.status = 'active'),
                      (SELECT count(*) FROM student_exercises e
                        WHERE e.source_id = s.id AND e.status = 'active'),
                      (SELECT count(*) FROM student_solutions sol
                        WHERE sol.source_id = s.id),
                      s.updated_at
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
                        "cards": int(r[9] or 0),
                        "exercises": int(r[10] or 0),
                        "solutions": int(r[11] or 0),
                        # Additive: when the status last changed. A scan retried
                        # today is live work even if it was created last week, so
                        # the app times "still in progress" from this (D-068).
                        "updated_at": r[12].isoformat() if r[12] else None,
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

        reader = pypdf.PdfReader(BytesIO(file_bytes))
        # An empty password opens files that only restrict printing or copying.
        if reader.is_encrypted and not reader.decrypt(""):
            return _bad(
                "That PDF is locked with a password. Save a copy without one and try again."
            )
        pages_in_pdf = len(reader.pages)
    except Exception:
        logger.warning("Could not read PDF page count", exc_info=True)
        return _bad("Could not read that PDF. The file may be damaged.")
    if pages_in_pdf < 1:
        return _bad("PDF has no pages")
    page_total = min(pages_in_pdf, MAX_PAGES_PER_SOURCE)

    with student_cursor(commit=False) as cur:
        cur.execute("SELECT id FROM student_sources WHERE id = %s", (source_id,))
        if cur.fetchone() is None:
            return _bad("Source not found", 404)
        # Checked here as well as in /extract: a refusal after the upload would
        # leave a scan in the list that can never be read.
        try:
            usage.check_allowance(cur, g.user_id, page_total)
        except usage.UsageLimitExceeded as exc:
            message = str(exc)
            if exc.scope == "daily" and page_total > exc.limit:
                # "Resets at midnight" is no help to a file that is over the
                # limit on its own: tomorrow would refuse it too.
                message = (
                    f"This PDF has {pages_in_pdf} pages, and you can add {exc.limit} a day. "
                    "Split it into smaller PDFs and add one today."
                )
            return jsonify({"error": message, "scope": exc.scope, "limit": exc.limit}), 429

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
    return (
        jsonify(
            {
                "source_id": source_id,
                "page_count": page_total,
                # Additive: more than page_count when the file was cut short.
                "pages_in_pdf": pages_in_pdf,
            }
        ),
        201,
    )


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

        previous_status = source[0]
        if source[0] == "extracting":
            running = _job_in_flight(cur, source_id, "extract")
            if running:
                # Idempotent: a double tap returns the job already in flight
                # rather than paying for the same pages twice.
                return jsonify({"job_id": running, "status": "already running"}), 202
            # The extraction it was waiting on is gone: start from "uploaded".
            previous_status = "uploaded"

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

    if not _dispatch(extract_source, source_id, job_id, previous_status):
        return _queue_down()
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
            "SELECT id, status, error, provider, model, tokens_in, tokens_out, "
            f"{_STALLED_SQL} "
            "FROM student_jobs WHERE source_id = %s AND type = 'extract' "
            "ORDER BY created_at DESC LIMIT 1",  # nosec B608 - _STALLED_SQL is a fixed string
            (JOB_LOST_AFTER_MINUTES, source_id),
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
                        "error": job_errors.for_student(job[2], job[1]),
                        "provider": job[3],
                        "model": job[4],
                        "tokens_in": job[5],
                        "tokens_out": job[6],
                        # Additive: queued so long it never reached a worker.
                        "stalled": bool(job[7]),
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


def _queue_generation(source_id, regenerate, previous_status):
    """Create a generate job and dispatch it. Returns the job id, or None if
    it could not be queued."""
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

    if not _dispatch(generate_source, source_id, job_id, previous_status, regenerate):
        return None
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
        previous_status = source[0]
        if source[0] == "generating":
            running = _job_in_flight(cur, source_id, "generate")
            if running:
                return jsonify({"job_id": running, "status": "already running"}), 202
            # Pages are read (checked below), so the source is ready to generate.
            previous_status = "ready"

        cur.execute(
            "SELECT count(*) FROM student_source_pages "
            "WHERE source_id = %s AND extracted_text IS NOT NULL",
            (source_id,),
        )
        if int(cur.fetchone()[0]) == 0:
            return _bad("Read the pages before generating from them", 409)

    job_id = _queue_generation(source_id, regenerate, previous_status)
    if job_id is None:
        return _queue_down()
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

        # The job first, then the items (D-062). Each statement here sees what
        # was committed when it started (READ COMMITTED), and the worker
        # commits the cards and status='done' together. Read in the other
        # order, a poll landing mid-commit saw zero cards and then 'done', and
        # the app told the student no cards had been made. Seeing 'done'
        # first guarantees the cards stored with it are visible below.
        cur.execute(
            f"""SELECT items_generated, items_rejected, rejected_samples, status, error,
                       {_STALLED_SQL}
                 FROM student_jobs
                WHERE source_id = %s AND type = 'generate'
             ORDER BY created_at DESC LIMIT 1""",  # nosec B608 - _STALLED_SQL is a fixed string
            (JOB_LOST_AFTER_MINUTES, source_id),
        )
        job = cur.fetchone()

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
                        "error": job_errors.for_student(job[4], job[3]),
                        "stalled": bool(job[5]),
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
# Review and practice (Phase 4)
# ---------------------------------------------------------------------------


def _row_to_state(row):
    """A student_card_state row as a scheduling.CardState."""
    if row is None or row[0] is None:
        return scheduling.CardState()
    return scheduling.CardState(
        due_at=row[0],
        stability=row[1],
        difficulty=row[2],
        reps=row[3] or 0,
        lapses=row[4] or 0,
        state=row[5] or "new",
        step=row[6],
        last_reviewed_at=row[7],
    )


@bp.route(f"{API}/review/queue", methods=["GET"])
@require_auth
def review_queue():
    """Cards due now, soonest first (spec §9).

    A card with no schedule row yet has never been reviewed and is due
    immediately — that is how a freshly generated deck enters the rotation
    without a separate "activate" step.
    """
    try:
        limit = min(int(request.args.get("limit", 50)), 200)
    except (TypeError, ValueError):
        limit = 50
    course_id = request.args.get("course_id")

    with student_cursor(commit=False) as cur:
        params = [limit]
        course_filter = ""
        if course_id:
            course_filter = "AND c.course_id = %s"
            params = [course_id, limit]

        cur.execute(
            f"""SELECT c.id, c.type, c.front, c.back, c.source_quote, c.course_id,
                       p.page_no, s.due_at, s.stability, s.difficulty, s.reps,
                       s.lapses, s.state, s.step, s.last_reviewed_at,
                       src.title, c.source_page_id
                  FROM student_cards c
             LEFT JOIN student_card_state s ON s.card_id = c.id
             LEFT JOIN student_source_pages p ON p.id = c.source_page_id
             LEFT JOIN student_sources src ON src.id = c.source_id
                 WHERE c.status = 'active'
                   AND (s.due_at IS NULL OR s.due_at <= CURRENT_TIMESTAMP)
                   {course_filter}
              ORDER BY s.due_at NULLS FIRST, c.created_at
                 LIMIT %s""",  # nosec B608 - course_filter is a fixed string
            params,
        )
        rows = cur.fetchall()

        cur.execute(
            """SELECT count(*) FROM student_cards c
          LEFT JOIN student_card_state s ON s.card_id = c.id
              WHERE c.status = 'active'
                AND (s.due_at IS NULL OR s.due_at <= CURRENT_TIMESTAMP)"""
        )
        due_total = int(cur.fetchone()[0])

    cards = []
    for r in rows:
        state = _row_to_state(r[7:15])
        cards.append(
            {
                "id": r[0],
                "type": r[1],
                "front": r[2],
                "back": r[3],
                "source_quote": r[4],
                "course_id": r[5],
                "page_no": r[6],
                # Additive (N3): the app titles each card window with its
                # source and links to the page photo. Older clients ignore them.
                "source_title": r[15],
                "source_page_id": r[16],
                "reps": state.reps,
                "state": state.state,
                # Shown on the buttons so the student can see what they are choosing.
                "intervals": scheduling.interval_minutes(state),
            }
        )
    return jsonify({"cards": cards, "due_total": due_total}), 200


#: The most reminder times one forecast answers: a fortnight of daily ones.
MAX_FORECAST_TIMES = 14


def _utc_naive(value):
    """An ISO 8601 time from the app as naive UTC, the way due_at is stored."""
    from datetime import datetime, timezone

    parsed = datetime.fromisoformat(value.strip())
    if parsed.tzinfo is None:
        raise ValueError("a time zone is required")
    return parsed.astimezone(timezone.utc).replace(tzinfo=None)


@bp.route(f"{API}/review/forecast", methods=["GET"])
@require_auth
def review_forecast():
    """How many cards will be due at each of the given times (N5, D-069).

    The app schedules its own reminders, on the phone, at the student's chosen
    time of day. It sends those moments (``?at=<ISO>&at=<ISO>``, each with its
    time zone) and gets back how many cards will be due by each one, counted
    exactly as the review queue counts them: active, and either never reviewed
    or due by then. The time zone stays on the phone; the server only compares
    instants.
    """
    raw = request.args.getlist("at")
    if not raw:
        return _bad("at is required: one or more ISO 8601 times")
    if len(raw) > MAX_FORECAST_TIMES:
        return _bad(f"at most {MAX_FORECAST_TIMES} times")
    try:
        moments = [_utc_naive(v) for v in raw]
    except ValueError:
        return _bad("each at must be an ISO 8601 time with a time zone")

    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT m.at,
                      (SELECT count(*) FROM student_cards c
                         LEFT JOIN student_card_state s ON s.card_id = c.id
                        WHERE c.status = 'active'
                          AND (s.due_at IS NULL OR s.due_at <= m.at))
                 FROM unnest(%s::timestamp[]) WITH ORDINALITY AS m(at, n)
             ORDER BY m.n""",
            (moments,),
        )
        rows = cur.fetchall()

    return (
        jsonify(
            {
                "forecast": [
                    {"at": at, "due": int(due)} for at, due in zip(raw, (r[1] for r in rows))
                ]
            }
        ),
        200,
    )


@bp.route(f"{API}/cards/<card_id>/review", methods=["POST"])
@csrf_exempt
@require_auth
def review_card(card_id):
    """Record a rating and reschedule the card.

    The schedule comes from a fixed algorithm, never a model (spec §5.1). The
    review is also written to student_card_reviews, which is the history the
    spec's §11 habit metric is computed from.
    """
    data = request.get_json(silent=True) or {}
    try:
        rating = int(data.get("rating"))
    except (TypeError, ValueError):
        return _bad("rating must be 1 (Again), 2 (Hard), 3 (Good) or 4 (Easy)")
    if rating not in scheduling.RATINGS:
        return _bad("rating must be 1 (Again), 2 (Hard), 3 (Good) or 4 (Easy)")

    with student_cursor() as cur:
        cur.execute(
            "SELECT id FROM student_cards WHERE id = %s AND status <> 'deleted'", (card_id,)
        )
        if cur.fetchone() is None:
            return _bad("Card not found", 404)

        cur.execute(
            """SELECT due_at, stability, difficulty, reps, lapses, state, step,
                      last_reviewed_at
                 FROM student_card_state WHERE card_id = %s""",
            (card_id,),
        )
        before = _row_to_state(cur.fetchone())
        after = scheduling.review(before, rating)

        elapsed_days = None
        if before.last_reviewed_at:
            elapsed_days = (
                after.last_reviewed_at - before.last_reviewed_at
            ).total_seconds() / 86400
        scheduled_days = (after.due_at - after.last_reviewed_at).total_seconds() / 86400

        cur.execute(
            """INSERT INTO student_card_state
                   (user_id, card_id, due_at, stability, difficulty, reps, lapses,
                    state, step, last_reviewed_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
          ON CONFLICT (card_id) DO UPDATE
                  SET due_at           = EXCLUDED.due_at,
                      stability        = EXCLUDED.stability,
                      difficulty       = EXCLUDED.difficulty,
                      reps             = EXCLUDED.reps,
                      lapses           = EXCLUDED.lapses,
                      state            = EXCLUDED.state,
                      step             = EXCLUDED.step,
                      last_reviewed_at = EXCLUDED.last_reviewed_at,
                      updated_at       = CURRENT_TIMESTAMP""",
            (
                g.user_id,
                card_id,
                after.due_at,
                after.stability,
                after.difficulty,
                after.reps,
                after.lapses,
                after.state,
                after.step,
                after.last_reviewed_at,
            ),
        )
        cur.execute(
            """INSERT INTO student_card_reviews
                   (user_id, card_id, rating, reviewed_at, elapsed_days, scheduled_days)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (g.user_id, card_id, rating, after.last_reviewed_at, elapsed_days, scheduled_days),
        )

    return (
        jsonify(
            {
                "card_id": card_id,
                "rating": rating,
                "due_at": after.due_at.isoformat(),
                "state": after.state,
                "reps": after.reps,
                "lapses": after.lapses,
            }
        ),
        200,
    )


@bp.route(f"{API}/cards/<card_id>/ask", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("10 per minute")
@rate_limit("120 per hour")
def ask_about_card(card_id):
    """Answer a question about one card, from the card's own page (D-058).

    Synchronous: one short AI call while the student waits, like marking.
    The citation in the answer is built from the page text, never taken from
    the model (services/student/ask.py). Conversations are not stored; the
    app sends the last few turns for context.
    """
    from services.student import ask

    data = request.get_json(silent=True) or {}
    try:
        question = ask.clean_question(data.get("question"))
    except ask.AskInputError as exc:
        return _bad(str(exc))
    history = ask.clean_history(data.get("history"))

    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT c.front, c.back, p.extracted_text, p.page_no
                 FROM student_cards c
            LEFT JOIN student_source_pages p ON p.id = c.source_page_id
                WHERE c.id = %s AND c.status <> 'deleted'""",
            (card_id,),
        )
        row = cur.fetchone()
        if row is None:
            return _bad("Card not found", 404)
        try:
            remaining = usage.check_question_allowance(cur, g.user_id)
        except usage.UsageLimitExceeded as exc:
            return jsonify({"error": str(exc), "scope": exc.scope, "limit": exc.limit}), 429

    from services.student.provider import ProviderError

    try:
        result, meta = ask.answer(
            {"front": row[0], "back": row[1]}, row[2], row[3], question, history
        )
    except ProviderError:
        logger.warning("Ask failed for card %s", card_id, exc_info=True)
        return _bad("We couldn't answer that just now. Try again in a moment.", 503)

    from workers.student_tasks import _log_ai_call

    with student_cursor() as cur:
        usage.record_question(cur, g.user_id)
        _log_ai_call(cur, g.user_id, None, meta)

    result["questions_left_today"] = max(0, remaining - 1)
    return jsonify(result), 200


@bp.route(f"{API}/practice", methods=["GET"])
@require_auth
def practice_queue():
    """Exercises to practise, by source or course (spec §9)."""
    source_id = request.args.get("source_id")
    course_id = request.args.get("course_id")
    try:
        limit = min(int(request.args.get("limit", 20)), 100)
    except (TypeError, ValueError):
        limit = 20

    clauses, params = ["e.status = 'active'"], []
    if source_id:
        clauses.append("e.source_id = %s")
        params.append(source_id)
    if course_id:
        clauses.append("e.course_id = %s")
        params.append(course_id)
    params.append(limit)

    with student_cursor(commit=False) as cur:
        cur.execute(
            f"""SELECT e.id, e.type, e.prompt, e.options, e.source_quote, p.page_no,
                       e.source_page_id
                  FROM student_exercises e
             LEFT JOIN student_source_pages p ON p.id = e.source_page_id
                 WHERE {' AND '.join(clauses)}
              ORDER BY p.page_no NULLS LAST, e.created_at
                 LIMIT %s""",  # nosec B608 - clauses are fixed strings
            params,
        )
        rows = cur.fetchall()

    # correct_answer is deliberately absent: it is not sent to the client until
    # the answer has been submitted and graded on the server.
    return (
        jsonify(
            {
                "exercises": [
                    {
                        "id": r[0],
                        "type": r[1],
                        "prompt": r[2],
                        "options": r[3],
                        "source_quote": r[4],
                        "page_no": r[5],
                        "page_id": r[6],
                    }
                    for r in rows
                ]
            }
        ),
        200,
    )


@bp.route(f"{API}/exercises/<exercise_id>/attempt", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("120 per hour")
def submit_attempt(exercise_id):
    """Grade one answer and record the attempt.

    Multiple choice and numeric are decided in code, with no model call
    (spec §8.6). A short answer is marked against its rubric, with every
    earned point evidenced by a span of the student's own answer — see
    services/student/rubric.py.

    The AI call deliberately happens **between** two short transactions
    rather than inside one. Holding a pooled connection open across a
    multi-second network call is how a pool runs out under load, and this is
    the first student endpoint that makes a model call inside a request.
    """
    data = request.get_json(silent=True) or {}
    answer = data.get("answer")
    if answer is None:
        return _bad("answer is required")

    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT type, correct_answer, tolerance, options, rubric, explanation,
                      prompt, rubric_points
                 FROM student_exercises
                WHERE id = %s AND status <> 'deleted'""",
            (exercise_id,),
        )
        row = cur.fetchone()
        if row is None:
            return _bad("Exercise not found", 404)

    exercise = {
        "type": row[0],
        "correct_answer": row[1],
        "tolerance": row[2],
        "options": row[3],
        "rubric": row[4],
        "prompt": row[6],
        "rubric_points": row[7],
    }
    explanation = row[5]

    result = grading.grade(exercise, answer)
    limit_error = None

    # A short answer that code could not decide needs the model. Everything
    # above this point cost nothing.
    if result.get("needs_rubric"):
        try:
            with student_cursor(commit=False) as cur:
                usage.check_grading_allowance(cur, g.user_id, 1)
            result = grading.grade_short(exercise, answer)
        except usage.UsageLimitExceeded as exc:
            # Saved and unmarked, which is a state the product already
            # supports. Nothing the student wrote is lost.
            limit_error = str(exc)
            result = _unmarked(str(exc))
        except Exception:
            # An outage is not a wrong answer, so it must not score zero.
            # exc_info=True carries the traceback, so the exception needs no name.
            logger.error("Short-answer marking failed for %s", exercise_id, exc_info=True)
            result = _unmarked("We could not mark this just now. Your answer is saved.")

    attempt_id = _store_attempt(g.user_id, exercise_id, answer, result)

    body = {
        "attempt_id": attempt_id,
        "exercise_id": exercise_id,
        "score": result["score"],
        "correct": result["correct"],
        "graded_by": result["graded_by"],
        "feedback": result["feedback"],
        "criteria": result.get("criteria") or [],
        "pending": bool(result.get("pending")),
        # Revealed only now the answer is in.
        "correct_answer": exercise["correct_answer"] if not result.get("pending") else None,
        "explanation": explanation,
    }
    if limit_error:
        body["limit_reached"] = True
    return jsonify(body), 200


def _unmarked(message):
    """The shape for an attempt that is saved but could not be marked."""
    return {
        "score": None,
        "correct": None,
        "graded_by": None,
        "feedback": message,
        "criteria": [],
        "ungrounded_claims": 0,
        "pending": True,
    }


def _store_attempt(user_id, exercise_id, answer, result):
    """Write the attempt, and count the marking only if marking happened."""
    import json

    criteria = result.get("criteria")
    # graded_at is set by the database, not by the application clock, and only
    # when marking actually happened. Postgres would accept the string 'now'
    # as a timestamp literal, which is a cast obscure enough to be a trap for
    # whoever reads this next.
    graded_at = "CURRENT_TIMESTAMP" if not result.get("pending") else "NULL"
    with student_cursor() as cur:
        cur.execute(
            f"""INSERT INTO student_attempts
                   (user_id, exercise_id, answer, score, feedback, graded_by,
                    criteria, graded_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, {graded_at})
               RETURNING id""",  # nosec B608 - graded_at is one of two literals above
            (
                user_id,
                exercise_id,
                str(answer)[:10000],
                result["score"],
                result["feedback"],
                result["graded_by"],
                json.dumps(criteria) if criteria else None,
            ),
        )
        attempt_id = cur.fetchone()[0]
        # Only a real model call is counted. A deterministic zero and a
        # refused marking both cost nothing and must not consume allowance.
        if result.get("graded_by") == "ai":
            usage.record_grading(cur, user_id, 1)
    return attempt_id


@bp.route(f"{API}/attempts/<attempt_id>/mark", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("60 per hour")
def mark_attempt(attempt_id):
    """Mark an attempt that was saved unmarked.

    Every short answer submitted before Phase 4c is sitting in the table with
    a null score, and so is every one submitted since whenever the daily cap
    was reached or a model was down. Rather than a bulk backfill that would
    spend a whole day's allowance in one sweep, marking is per attempt and
    goes through the same cap as a fresh submission.
    """
    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT a.answer, a.score, e.id, e.type, e.rubric, e.rubric_points,
                      e.prompt, e.explanation
                 FROM student_attempts a
                 JOIN student_exercises e ON e.id = a.exercise_id
                WHERE a.id = %s""",
            (attempt_id,),
        )
        row = cur.fetchone()
        if row is None:
            return _bad("Attempt not found", 404)
        if row[1] is not None:
            return _bad("That attempt has already been marked", 409)
        if (row[3] or "").lower() != "short":
            return _bad("Only short answers are marked this way", 409)

        try:
            usage.check_grading_allowance(cur, g.user_id, 1)
        except usage.UsageLimitExceeded as exc:
            return jsonify({"error": str(exc), "scope": exc.scope, "limit": exc.limit}), 429

    exercise = {
        "type": row[3],
        "rubric": row[4],
        "rubric_points": row[5],
        "prompt": row[6],
    }

    try:
        result = grading.grade_short(exercise, row[0])
    except Exception:
        logger.error("Marking attempt %s failed", attempt_id, exc_info=True)
        return _bad("We could not mark this just now. Your answer is still saved.", 503)

    import json

    with student_cursor() as cur:
        cur.execute(
            """UPDATE student_attempts
                  SET score = %s, feedback = %s, graded_by = %s, criteria = %s,
                      graded_at = CURRENT_TIMESTAMP
                WHERE id = %s AND score IS NULL""",
            (
                result["score"],
                result["feedback"],
                result["graded_by"],
                json.dumps(result.get("criteria") or []),
                attempt_id,
            ),
        )
        if cur.rowcount == 0:
            # Marked by a concurrent request between the read and the write.
            return _bad("That attempt has already been marked", 409)
        if result.get("graded_by") == "ai":
            usage.record_grading(cur, g.user_id, 1)

    return jsonify(
        {
            "attempt_id": attempt_id,
            "score": result["score"],
            "correct": result["correct"],
            "graded_by": result["graded_by"],
            "feedback": result["feedback"],
            "criteria": result.get("criteria") or [],
            "explanation": row[7],
        }
    )


@bp.route(f"{API}/attempts/unmarked", methods=["GET"])
@require_auth
def unmarked_attempts():
    """Short answers still waiting to be marked, oldest first."""
    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT a.id, a.answer, a.created_at, e.prompt
                 FROM student_attempts a
                 JOIN student_exercises e ON e.id = a.exercise_id
                WHERE a.score IS NULL AND e.type = 'short'
                ORDER BY a.created_at
                LIMIT 50"""
        )
        rows = cur.fetchall()
    return jsonify(
        {
            "attempts": [
                {
                    "id": r[0],
                    "answer": r[1],
                    "created_at": r[2].isoformat() if r[2] else None,
                    "prompt": r[3],
                }
                for r in rows
            ]
        }
    )


#: What a time zone name can look like ("America/New_York", "Etc/GMT+5").
_TZ_NAME = re.compile(r"[A-Za-z0-9_+/-]{1,64}")


@bp.route(f"{API}/home", methods=["GET"])
@require_auth
def student_home():
    """What the home screen needs: due count, streak, recent sources.

    ``tz`` is the phone's time zone name. "Today" and the streak are counted
    in it: counted in UTC, an evening of study in Boston lands on the next day
    and two evenings in a row can read as a streak of one (D-072). A caller
    that sends none gets UTC days, as before.
    """
    tz = request.args.get("tz") or "UTC"
    if not _TZ_NAME.fullmatch(tz):
        tz = "UTC"
    try:
        return jsonify(_home(tz)), 200
    except psycopg2.errors.InvalidParameterValue:
        # Postgres is the judge of what a zone is, since it does the counting.
        logger.info("Unknown time zone %r; counting days in UTC", tz)
        return jsonify(_home("UTC")), 200


def _home(tz):
    """The home screen's numbers, with days counted in the time zone *tz*."""
    with student_cursor(commit=False) as cur:
        cur.execute(
            """SELECT count(*) FROM student_cards c
          LEFT JOIN student_card_state s ON s.card_id = c.id
              WHERE c.status = 'active'
                AND (s.due_at IS NULL OR s.due_at <= CURRENT_TIMESTAMP)"""
        )
        due_today = int(cur.fetchone()[0])

        cur.execute("SELECT daily_goal FROM student_profiles WHERE user_id = %s", (g.user_id,))
        goal_row = cur.fetchone()

        # reviewed_at is stored without a zone, in UTC (services/student/
        # scheduling.py), so it is read as UTC and then moved to the phone's.
        cur.execute(
            """SELECT (CURRENT_TIMESTAMP AT TIME ZONE %(tz)s)::date,
                      count(*) FILTER (
                          WHERE (reviewed_at AT TIME ZONE 'UTC' AT TIME ZONE %(tz)s)::date
                              = (CURRENT_TIMESTAMP AT TIME ZONE %(tz)s)::date)
                 FROM student_card_reviews
                WHERE reviewed_at > (CURRENT_TIMESTAMP AT TIME ZONE 'UTC') - interval '2 days'""",
            {"tz": tz},
        )
        today, reviewed_today = cur.fetchone()

        # Consecutive days ending today or yesterday, counted from the review
        # log rather than stored — a stored streak drifts the moment anything
        # else writes to it.
        cur.execute(
            """SELECT DISTINCT (reviewed_at AT TIME ZONE 'UTC' AT TIME ZONE %s)::date AS d
                 FROM student_card_reviews
             ORDER BY d DESC LIMIT 400""",
            (tz,),
        )
        days = [r[0] for r in cur.fetchall()]

        # Enough for the app to open the right screen from a tap, and to show
        # the first page. A PDF has no page photo, so it gets no thumbnail id.
        cur.execute(
            """SELECT s.id, s.title, s.status, s.page_count, s.mode, s.kind,
                      (SELECT count(*) FROM student_cards k
                        WHERE k.source_id = s.id AND k.status = 'active'),
                      (SELECT count(*) FROM student_exercises e
                        WHERE e.source_id = s.id AND e.status = 'active'),
                      CASE WHEN s.kind = 'photos' THEN
                          (SELECT p.id FROM student_source_pages p
                            WHERE p.source_id = s.id AND p.storage_path IS NOT NULL
                         ORDER BY p.page_no LIMIT 1)
                      END
                 FROM student_sources s
             ORDER BY s.updated_at DESC LIMIT 5"""
        )
        recent = cur.fetchall()

    return {
        "due_today": due_today,
        "reviewed_today": int(reviewed_today),
        "daily_goal": goal_row[0] if goal_row else 20,
        "streak_days": _streak(days, today),
        "recent_sources": [
            {
                "id": r[0],
                "title": r[1],
                "status": r[2],
                "page_count": r[3],
                "mode": r[4],
                "kind": r[5],
                "cards": int(r[6] or 0),
                "exercises": int(r[7] or 0),
                "thumb_page_id": r[8],
            }
            for r in recent
        ],
    }


def _streak(days, today):
    """Consecutive days in *days* (newest first) ending today or yesterday."""
    one = datetime.timedelta(days=1)
    if not days or days[0] not in (today, today - one):
        return 0
    streak, expected = 0, days[0]
    for day in days:
        if day != expected:
            break
        streak += 1
        expected -= one
    return streak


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

    ``kind`` says what the file is. Every page of a PDF points at the whole
    document, which an image view cannot show, so for those the page's text
    comes back too: it is what the cards were made from.
    """
    with student_cursor(commit=False) as cur:
        cur.execute(
            "SELECT storage_path, page_no, extracted_text FROM student_source_pages "
            "WHERE id = %s AND storage_path IS NOT NULL",
            (page_id,),
        )
        row = cur.fetchone()
    if row is None:
        return _bad("Page not found", 404)
    is_pdf = str(row[0]).lower().endswith(".pdf")
    return (
        jsonify(
            {
                "token": create_media_token("student_page", page_id),
                "kind": "pdf" if is_pdf else "image",
                "page_no": row[1],
                "text": row[2] if is_pdf else None,
            }
        ),
        200,
    )


@bp.route(f"{API}/pages/<page_id>/thumbnail", methods=["GET"])
@require_auth
@rate_limit("300 per hour")
def page_thumbnail(page_id):
    """A tiny JPEG of one page photo, for the app's Home list (D-072).

    Takes the bearer token, not a media token: the app's image view can send a
    header, so one request does it, and the phone then keeps the picture.
    """
    with student_cursor(commit=False) as cur:
        cur.execute("SELECT storage_path FROM student_source_pages WHERE id = %s", (page_id,))
        row = cur.fetchone()
    if row is None or not row[0] or str(row[0]).lower().endswith(".pdf"):
        return _bad("No picture for that page", 404)

    try:
        image_bytes = storage.download_student_file(row[0])
    except ValueError:
        return _bad("Storage is not configured", 503)
    if not image_bytes:
        return _bad("Could not read that page", 502)
    small = thumbs.make_thumbnail(image_bytes)
    if small is None:
        return _bad("No picture for that page", 404)
    return Response(small, mimetype="image/jpeg")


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


# ---------------------------------------------------------------------------
# Solve mode (spec §8.5, Phase 4b)
# ---------------------------------------------------------------------------


def _solution_json(row):
    """One solution row as the UI wants it.

    `steps` comes back from psycopg2 already decoded (JSONB), but a row written
    before this phase, or by hand, can hold a string — so it is coerced rather
    than assumed.
    """
    import json

    steps = row[3]
    if isinstance(steps, str):
        try:
            steps = json.loads(steps)
        except ValueError:
            steps = []

    return {
        "id": row[0],
        "source_id": row[1],
        "problem": row[2],
        "steps": steps or [],
        "computed_answer": row[4],
        # `ai_answer` is deliberately included: the student can see what the
        # model claimed when it disagreed with the engine. Hiding it would make
        # the correction notice unverifiable from the outside.
        "ai_answer": row[5],
        "verified": bool(row[6]),
        "method": row[7],
        "mismatch": bool(row[8]),
        "steps_total": row[9] or 0,
        "steps_verified": row[10] or 0,
        "unverified_reason": row[11],
        "created_at": row[12].isoformat() if row[12] else None,
    }


_SOLUTION_COLUMNS = (
    "id, source_id, problem_latex, steps, computed_answer, ai_answer, verified, "
    "method, mismatch_logged, steps_total, steps_verified, unverified_reason, created_at"
)


@bp.route(f"{API}/sources/<source_id>/solve", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("60 per hour")
def start_solve(source_id):
    """Queue a solve for a photographed problem. Returns 202 with a job id.

    Only for a source created with ``mode='problem'``. Pointing this at a
    20-page lecture scan would read one page, charge for it and return a
    solution to whatever happened to be on it — so it is refused rather than
    quietly doing something useless.
    """
    with student_cursor() as cur:
        cur.execute(
            "SELECT mode, status FROM student_sources WHERE id = %s",
            (source_id,),
        )
        source = cur.fetchone()
        if source is None:
            return _bad("Source not found", 404)
        if source[0] != "problem":
            return _bad("Solve mode needs a source created with mode 'problem'", 409)

        running = _job_in_flight(cur, source_id, "solve")
        if running:
            # Idempotent, same as extraction: a double tap joins the job in
            # flight instead of paying for the same photo twice.
            return jsonify({"job_id": running, "status": "already running"}), 202
        previous_status = "uploaded" if source[1] == "solving" else source[1]

        cur.execute(
            "SELECT count(*) FROM student_source_pages WHERE source_id = %s",
            (source_id,),
        )
        if int(cur.fetchone()[0]) == 0:
            return _bad("Upload a photo of the problem first", 409)

        try:
            usage.check_allowance(cur, g.user_id, 1)
        except usage.UsageLimitExceeded as exc:
            return jsonify({"error": str(exc), "scope": exc.scope, "limit": exc.limit}), 429

        cur.execute(
            "INSERT INTO student_jobs (user_id, source_id, type, status) "
            "VALUES (%s, %s, 'solve', 'queued') RETURNING id",
            (g.user_id, source_id),
        )
        job_id = cur.fetchone()[0]
        cur.execute(
            "UPDATE student_sources SET status = 'solving', "
            "updated_at = CURRENT_TIMESTAMP WHERE id = %s",
            (source_id,),
        )

    from workers.student_tasks import solve_problem

    if not _dispatch(solve_problem, source_id, job_id, previous_status):
        return _queue_down()
    return jsonify({"job_id": job_id, "status": "queued"}), 202


@bp.route(f"{API}/sources/<source_id>/solve/status", methods=["GET"])
@require_auth
def solve_status(source_id):
    """Progress for the solving screen, with the solution id once it exists."""
    with student_cursor(commit=False) as cur:
        cur.execute("SELECT id FROM student_sources WHERE id = %s", (source_id,))
        if cur.fetchone() is None:
            return _bad("Source not found", 404)

        cur.execute(
            f"SELECT status, error, {_STALLED_SQL} FROM student_jobs "
            "WHERE source_id = %s AND type = 'solve' "
            "ORDER BY created_at DESC LIMIT 1",  # nosec B608 - _STALLED_SQL is a fixed string
            (JOB_LOST_AFTER_MINUTES, source_id),
        )
        job = cur.fetchone()

        cur.execute(
            "SELECT id, verified, steps_verified, steps_total FROM student_solutions "
            "WHERE source_id = %s ORDER BY created_at DESC LIMIT 1",
            (source_id,),
        )
        solution = cur.fetchone()

    return jsonify(
        {
            "status": (job[0] if job else "none"),
            "error": (job_errors.for_student(job[1], job[0]) if job else None),
            "stalled": (bool(job[2]) if job else False),
            "solution_id": (solution[0] if solution else None),
            "verified": (bool(solution[1]) if solution else None),
            "steps_verified": (solution[2] if solution else None),
            "steps_total": (solution[3] if solution else None),
        }
    )


@bp.route(f"{API}/solutions/<solution_id>", methods=["GET"])
@require_auth
def get_solution(solution_id):
    """One verified (or explicitly unverified) solution."""
    with student_cursor(commit=False) as cur:
        cur.execute(
            f"SELECT {_SOLUTION_COLUMNS} FROM student_solutions WHERE id = %s",
            (solution_id,),
        )
        row = cur.fetchone()
    if row is None:
        return _bad("Solution not found", 404)
    return jsonify(_solution_json(row))


@bp.route(f"{API}/solutions", methods=["GET"])
@require_auth
def list_solutions():
    """Recent solutions, newest first. The solve screen opens on this."""
    try:
        limit = min(max(int(request.args.get("limit", 20)), 1), 50)
    except (TypeError, ValueError):
        limit = 20

    with student_cursor(commit=False) as cur:
        cur.execute(
            f"SELECT {_SOLUTION_COLUMNS} FROM student_solutions "
            "ORDER BY created_at DESC LIMIT %s",
            (limit,),
        )
        rows = cur.fetchall()
    return jsonify({"solutions": [_solution_json(row) for row in rows]})


@bp.route(f"{API}/solutions/<solution_id>", methods=["DELETE"])
@csrf_exempt
@require_auth
def delete_solution(solution_id):
    """Throw one solution away. The photo it came from is left alone."""
    with student_cursor() as cur:
        cur.execute("DELETE FROM student_solutions WHERE id = %s", (solution_id,))
        if cur.rowcount == 0:
            return _bad("Solution not found", 404)
    return jsonify({"deleted": solution_id})


# ---------------------------------------------------------------------------
# Devices — where a push notification goes (N1, D-054)
# ---------------------------------------------------------------------------

DEVICE_PLATFORMS = ("ios", "android")
MAX_PUSH_TOKEN = 512


@bp.route(f"{API}/devices", methods=["POST"])
@csrf_exempt
@require_auth
@rate_limit("60 per hour")
def register_device():
    """Record (or refresh) this phone as a place to send notifications.

    The native app calls this after sign-in and on every launch, so
    ``last_seen_at`` says which phones are still in use. Registering a token
    another account holds moves it here: one phone, one destination, so a
    student who signs out and hands the phone on does not keep receiving
    their notifications on it (``student_claim_push_token``, migration 024).
    """
    data = request.get_json(silent=True) or {}
    platform = (data.get("platform") or "").strip().lower()
    token = (data.get("push_token") or "").strip()
    app_version = (data.get("app_version") or "").strip()[:32] or None
    if platform not in DEVICE_PLATFORMS:
        return _bad("platform must be ios or android")
    if not token:
        return _bad("push_token is required")
    if len(token) > MAX_PUSH_TOKEN:
        return _bad(f"push_token must be {MAX_PUSH_TOKEN} characters or fewer")

    with student_cursor() as cur:
        cur.execute("SELECT student_claim_push_token(%s)", (token,))
        cur.execute(
            "INSERT INTO student_devices (user_id, platform, push_token, app_version) "
            "VALUES (%s, %s, %s, %s) "
            "ON CONFLICT (push_token) DO UPDATE SET platform = EXCLUDED.platform, "
            "app_version = EXCLUDED.app_version, last_seen_at = NOW() "
            "RETURNING id",
            (g.user_id, platform, token, app_version),
        )
        device_id = cur.fetchone()[0]
    return jsonify({"id": device_id, "platform": platform}), 200


@bp.route(f"{API}/devices", methods=["DELETE"])
@csrf_exempt
@require_auth
def unregister_device():
    """Stop notifying this phone. Called on sign-out, before the token goes.

    Answers 200 whether or not the token was registered: a sign-out must
    never fail on this, and a phone that was never registered is already in
    the state the caller wants.
    """
    data = request.get_json(silent=True) or {}
    token = (data.get("push_token") or "").strip()
    if not token:
        return _bad("push_token is required")
    with student_cursor() as cur:
        cur.execute("DELETE FROM student_devices WHERE push_token = %s", (token,))
        removed = cur.rowcount
    return jsonify({"removed": removed}), 200
