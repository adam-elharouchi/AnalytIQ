"""
Supabase Storage Client for AnalytIQ
Handles PDF file uploads, downloads, and migrations to Supabase Storage
"""

import logging
import config

logger = logging.getLogger(__name__)

# Supabase configuration
SUPABASE_URL = config.SUPABASE_URL
SUPABASE_KEY = config.SUPABASE_KEY
SUPABASE_BUCKET = config.SUPABASE_BUCKET

# Initialize Supabase client
try:
    from supabase import create_client, Client

    if SUPABASE_URL and SUPABASE_KEY:
        supabase: Client = create_client(SUPABASE_URL, SUPABASE_KEY)
        logger.info("Supabase client initialized (bucket: %s)", SUPABASE_BUCKET)
    else:
        supabase = None
        logger.warning("Supabase credentials not configured")
except ImportError:
    supabase = None
    logger.warning("Supabase library not installed")


def upload_pdf(file_bytes, filename):
    """
    Upload PDF to Supabase Storage

    Args:
        file_bytes: PDF file as bytes
        filename: Filename to store (should be unique)

    Returns:
        str: Public URL of uploaded file, or None if failed
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")

    try:
        # Upload file to storage
        supabase.storage.from_(SUPABASE_BUCKET).upload(
            path=filename, file=file_bytes, file_options={"content-type": "application/pdf"}
        )

        # Get public URL
        public_url = supabase.storage.from_(SUPABASE_BUCKET).get_public_url(filename)

        return public_url

    except Exception as e:
        logger.error("Error uploading PDF: %s", e)
        return None


def get_pdf_url(filename, expires_in=3600):
    """
    Get signed URL for PDF (valid for specified duration)

    Args:
        filename: Filename in storage
        expires_in: URL expiration time in seconds (default: 1 hour)

    Returns:
        str: Signed URL, or None if failed
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")

    try:
        # Create signed URL
        signed_url = supabase.storage.from_(SUPABASE_BUCKET).create_signed_url(
            path=filename, expires_in=expires_in
        )

        return signed_url["signedURL"] if signed_url else None

    except Exception as e:
        logger.error("Error getting PDF URL: %s", e)
        return None


def delete_pdf(filename):
    """
    Delete PDF from Supabase Storage

    Args:
        filename: Filename to delete

    Returns:
        bool: True if successful, False otherwise
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")

    try:
        supabase.storage.from_(SUPABASE_BUCKET).remove([filename])
        return True

    except Exception as e:
        logger.error("Error deleting PDF: %s", e)
        return False


def get_presigned_upload_url(storage_path):
    """
    Create a presigned upload URL for direct browser-to-Supabase upload.

    Args:
        storage_path: Unique path in the bucket (e.g. "chapters/abc123_file.pdf")

    Returns:
        dict with {"signedURL": str, "token": str, "path": str}, or None on failure.
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")
    try:
        response = supabase.storage.from_(SUPABASE_BUCKET).create_signed_upload_url(storage_path)
        return response
    except Exception as e:
        logger.error("Error creating presigned upload URL: %s", e)
        return None


def migrate_pdf_from_db(chapter_id, pdf_data, pdf_filename):
    """
    Migrate a single PDF from database to Supabase Storage

    Args:
        chapter_id: Chapter ID
        pdf_data: PDF bytes from database
        pdf_filename: Original filename

    Returns:
        dict: {'success': bool, 'url': str or None, 'error': str or None}
    """
    if not supabase:
        return {"success": False, "url": None, "error": "Supabase client not initialized"}

    try:
        # Generate unique filename
        import uuid

        unique_filename = f"{chapter_id}_{uuid.uuid4().hex[:8]}_{pdf_filename}"

        # Upload to Supabase
        public_url = upload_pdf(bytes(pdf_data), unique_filename)

        if not public_url:
            return {"success": False, "url": None, "error": "Upload failed"}

        return {"success": True, "url": public_url, "error": None, "filename": unique_filename}

    except Exception as e:
        return {"success": False, "url": None, "error": str(e)}


def storage_health_check():
    """
    Check if Supabase Storage is accessible

    Returns:
        dict: {'healthy': bool, 'message': str}
    """
    if not supabase:
        return {"healthy": False, "message": "Supabase client not initialized"}

    try:
        # Try to list files (no limit parameter in newer API)
        supabase.storage.from_(SUPABASE_BUCKET).list()
        return {"healthy": True, "message": "Supabase Storage accessible"}

    except Exception as e:
        logger.error("Supabase Storage health check failed: %s", e)
        return {"healthy": False, "message": "Supabase Storage unavailable"}


# ---------------------------------------------------------------------------
# Student scan storage (AnalytIQ Mobile)
#
# Student page images and PDFs live in the same private bucket as the professor
# PDFs, under a students/<user_id>/<source_id>/ prefix. One bucket rather than
# two because the bucket's private setting is configured in the Supabase
# dashboard, not in code — a second bucket is a second thing to get wrong, and
# a public one would quietly undo spec §5.7.
#
# Nothing here returns a public URL. Reads go through get_student_file_url(),
# which issues a short-lived signed URL, so a storage path on its own grants
# nothing. The functions above are untouched: the professor paths keep their
# existing behaviour.
# ---------------------------------------------------------------------------

STUDENT_PREFIX = "students"

# Only formats a phone camera or a scan actually produces.
_STUDENT_CONTENT_TYPES = {
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "heic": "image/heic",
    "pdf": "application/pdf",
}


def student_content_type(extension):
    """Map a file extension to a content type, or None if we do not accept it."""
    return _STUDENT_CONTENT_TYPES.get((extension or "").lower().lstrip("."))


def student_storage_path(user_id, source_id, filename):
    """Build the storage path for one student file.

    The user_id is the first path segment so that deleting an account is a
    prefix delete rather than a search, which is what makes spec §12's "removes
    every stored file for that user" straightforward to implement and to test.
    """
    safe_name = str(filename).replace("/", "_").replace("..", "_")
    return f"{STUDENT_PREFIX}/{user_id}/{source_id}/{safe_name}"


def upload_student_file(file_bytes, storage_path, content_type):
    """Upload one student file. Returns the storage path, or None on failure.

    Deliberately returns the path and not a URL: callers store the path, and a
    URL is minted per read with a short expiry.
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")
    try:
        supabase.storage.from_(SUPABASE_BUCKET).upload(
            path=storage_path,
            file=file_bytes,
            file_options={"content-type": content_type},
        )
        return storage_path
    except Exception as e:
        logger.error("Error uploading student file: %s", e)
        return None


def get_student_file_url(storage_path, expires_in=300):
    """Signed URL for one student file. Five minutes by default.

    Shorter than the professor default of an hour: these URLs are handed to a
    phone that is about to render the image, not pasted into a page that may sit
    open. A leaked link should expire before it is useful.
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")
    try:
        signed = supabase.storage.from_(SUPABASE_BUCKET).create_signed_url(
            path=storage_path, expires_in=expires_in
        )
        return signed["signedURL"] if signed else None
    except Exception as e:
        logger.error("Error signing student file URL: %s", e)
        return None


def get_student_upload_url(storage_path):
    """Presigned URL for a direct phone-to-Supabase upload.

    Keeps ten page photos off the Flask dyno entirely. Returns the dict Supabase
    gives back ({"signedURL", "token", "path"}), or None.
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")
    try:
        return supabase.storage.from_(SUPABASE_BUCKET).create_signed_upload_url(storage_path)
    except Exception as e:
        logger.error("Error creating student upload URL: %s", e)
        return None


def delete_student_file(storage_path):
    """Delete one student file. True on success."""
    if not supabase:
        raise ValueError("Supabase client not initialized")
    try:
        supabase.storage.from_(SUPABASE_BUCKET).remove([storage_path])
        return True
    except Exception as e:
        logger.error("Error deleting student file: %s", e)
        return False


_LIST_PAGE = 100  # Supabase's own default page size for bucket.list


def _list_all(bucket, prefix):
    """Every entry directly under *prefix*, across as many pages as it takes.

    ``bucket.list`` returns at most one page (100 by default) and says nothing
    about the rest, so a single call silently truncates: a student with 101
    scans would keep their 101st forever.
    """
    entries, offset = [], 0
    while True:
        page = bucket.list(prefix, {"limit": _LIST_PAGE, "offset": offset}) or []
        entries.extend(page)
        if len(page) < _LIST_PAGE:
            return entries
        offset += _LIST_PAGE


def delete_student_files(user_id):
    """Delete every stored file belonging to one student.

    Walks students/<user_id>/ and removes everything under it. Returns the
    number of files deleted, or -1 if listing or removal failed — callers
    refuse the account delete rather than reporting a clean delete that did
    not happen, because spec §12 requires account deletion to remove files as
    well as rows (D-050).

    Every path is collected before anything is removed. Removing while paging
    would shift the offsets under the listing and skip files.
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")
    prefix = f"{STUDENT_PREFIX}/{user_id}"
    try:
        bucket = supabase.storage.from_(SUPABASE_BUCKET)
        paths = []
        # One level per source, then the files inside it.
        for source_entry in _list_all(bucket, prefix):
            source_name = source_entry.get("name")
            if not source_name:
                continue
            source_prefix = f"{prefix}/{source_name}"
            paths.extend(
                f"{source_prefix}/{f['name']}"
                for f in _list_all(bucket, source_prefix)
                if f.get("name")
            )
        for i in range(0, len(paths), _LIST_PAGE):
            bucket.remove(paths[i : i + _LIST_PAGE])
        return len(paths)
    except Exception as e:
        logger.error("Error deleting student files for %s: %s", user_id, e)
        return -1


def download_student_file(storage_path):
    """Fetch one student file's bytes, for the extraction worker.

    The worker needs the actual image or PDF to send to the model, and a signed
    URL would mean a second round trip plus a URL that could outlive the job.
    Returns bytes, or None if the object is missing.
    """
    if not supabase:
        raise ValueError("Supabase client not initialized")
    try:
        return supabase.storage.from_(SUPABASE_BUCKET).download(storage_path)
    except Exception as e:
        logger.error("Error downloading student file %s: %s", storage_path, e)
        return None
