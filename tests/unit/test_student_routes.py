"""
tests/unit/test_student_routes.py — behavioural tests for the student API.

Covers the Phase 1 endpoints of AnalytIQ_Mobile_Spec.pdf:

  GET/PUT /api/v1/student/profile
  GET/POST /api/v1/student/courses
  POST/GET /api/v1/student/sources
  GET/DELETE /api/v1/student/sources/<id>
  POST /api/v1/student/sources/<id>/upload-url
  POST /api/v1/student/sources/<id>/pages
  POST /api/v1/student/sources/<id>/pdf
  GET  /api/v1/student/pages/<id>/access-token
  GET  /api/v1/student/pages/<id>/image
  GET  /api/v1/student/pages/<id>/thumbnail

The database is mocked here; the isolation guarantees these routes depend on are
tested for real in tests/integration/test_student_isolation.py. What this file
checks is the layer above: validation, status codes, and the two rules a mocked
cursor can still prove — that a client cannot aim an upload at someone else's
storage prefix, and that an unsigned image request is refused.
"""

import io
from unittest.mock import MagicMock, patch

import pytest

AUTH = {"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}
OTHER = {"X-Test-User-ID": "stu-2", "X-Test-User-Role": "student"}


@pytest.fixture
def cursor():
    """A mock cursor standing in for student_cursor()'s context manager."""
    cur = MagicMock()
    cur.fetchone.return_value = None
    cur.fetchall.return_value = []
    cur.rowcount = 0
    return cur


@pytest.fixture
def student_cursor(cursor):
    """Patch student_cursor so routes get the mock cursor."""
    with patch("blueprints.student.student_cursor") as sc:
        sc.return_value.__enter__.return_value = cursor
        sc.return_value.__exit__.return_value = False
        yield sc


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------


class TestProfile:
    def test_get_profile_returns_existing(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("p-1", "Alice", "Hult", 20)
        resp = client.get("/api/v1/student/profile", headers=AUTH)
        assert resp.status_code == 200
        assert resp.get_json()["display_name"] == "Alice"

    def test_get_profile_creates_one_on_first_access(self, client, student_cursor, cursor):
        # First SELECT misses, the INSERT then returns the new row.
        cursor.fetchone.side_effect = [None, ("p-new", None, None, 20)]
        resp = client.get("/api/v1/student/profile", headers=AUTH)
        assert resp.status_code == 200
        assert resp.get_json()["id"] == "p-new"
        assert any("INSERT INTO student_profiles" in str(c) for c in cursor.execute.call_args_list)

    def test_requires_authentication(self, client):
        assert client.get("/api/v1/student/profile").status_code in (401, 403)

    def test_update_rejects_out_of_range_daily_goal(self, client, student_cursor):
        resp = client.put("/api/v1/student/profile", json={"daily_goal": 9999}, headers=AUTH)
        assert resp.status_code == 400

    def test_update_rejects_non_numeric_daily_goal(self, client, student_cursor):
        resp = client.put("/api/v1/student/profile", json={"daily_goal": "lots"}, headers=AUTH)
        assert resp.status_code == 400

    def test_update_accepts_a_valid_goal(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("p-1", "Alice", "Hult", 30)
        resp = client.put("/api/v1/student/profile", json={"daily_goal": 30}, headers=AUTH)
        assert resp.status_code == 200
        assert resp.get_json()["daily_goal"] == 30


# ---------------------------------------------------------------------------
# Courses
# ---------------------------------------------------------------------------


class TestCourses:
    def test_create_requires_a_name(self, client, student_cursor):
        assert client.post("/api/v1/student/courses", json={}, headers=AUTH).status_code == 400

    def test_create_rejects_a_blank_name(self, client, student_cursor):
        resp = client.post("/api/v1/student/courses", json={"name": "   "}, headers=AUTH)
        assert resp.status_code == 400

    def test_create_returns_201(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("c-1", "Corporate Finance", "#2569f4")
        resp = client.post(
            "/api/v1/student/courses", json={"name": "Corporate Finance"}, headers=AUTH
        )
        assert resp.status_code == 201
        assert resp.get_json()["name"] == "Corporate Finance"

    def test_list_returns_courses(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = [("c-1", "Stats", None)]
        resp = client.get("/api/v1/student/courses", headers=AUTH)
        assert resp.status_code == 200
        assert len(resp.get_json()["courses"]) == 1


# ---------------------------------------------------------------------------
# Sources
# ---------------------------------------------------------------------------


class TestSources:
    def test_create_defaults_to_page_photos(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1", "uploaded", None)
        resp = client.post("/api/v1/student/sources", json={}, headers=AUTH)
        assert resp.status_code == 201
        body = resp.get_json()
        assert body["mode"] == "page" and body["kind"] == "photos"

    def test_create_accepts_problem_mode(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1", "uploaded", None)
        resp = client.post("/api/v1/student/sources", json={"mode": "problem"}, headers=AUTH)
        assert resp.status_code == 201
        assert resp.get_json()["mode"] == "problem"

    def test_create_rejects_an_unknown_mode(self, client, student_cursor):
        resp = client.post("/api/v1/student/sources", json={"mode": "video"}, headers=AUTH)
        assert resp.status_code == 400

    def test_create_rejects_an_unknown_kind(self, client, student_cursor):
        resp = client.post("/api/v1/student/sources", json={"kind": "audio"}, headers=AUTH)
        assert resp.status_code == 400

    def test_create_404s_on_a_course_that_is_not_yours(self, client, student_cursor, cursor):
        """RLS hides another student's course, so the lookup simply misses."""
        cursor.fetchone.return_value = None
        resp = client.post(
            "/api/v1/student/sources", json={"course_id": "someone-elses"}, headers=AUTH
        )
        assert resp.status_code == 404

    def test_get_unknown_source_is_404(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert client.get("/api/v1/student/sources/nope", headers=AUTH).status_code == 404

    def test_get_source_lists_its_pages(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1", "Lecture 1", "page", "photos", "uploaded", 2)
        # The 7th column is confidence, added with extraction in Phase 2.
        cursor.fetchall.return_value = [
            ("pg-1", 1, "students/stu-1/s-1/1.jpg", "hash1", None, False, None),
            ("pg-2", 2, "students/stu-1/s-1/2.jpg", "hash2", "text", True, 0.92),
        ]
        resp = client.get("/api/v1/student/sources/s-1", headers=AUTH)
        assert resp.status_code == 200
        pages = resp.get_json()["pages"]
        assert len(pages) == 2 and pages[0]["has_image"] is True

    def test_delete_unknown_source_is_404(self, client, student_cursor, cursor):
        cursor.fetchall.return_value = []
        cursor.fetchone.return_value = None
        assert client.delete("/api/v1/student/sources/nope", headers=AUTH).status_code == 404

    @patch("blueprints.student.storage.delete_student_file", return_value=True)
    def test_delete_removes_stored_files_too(self, mock_del, client, student_cursor, cursor):
        cursor.fetchall.return_value = [("students/stu-1/s-1/1.jpg",)]
        cursor.fetchone.return_value = ("s-1",)
        resp = client.delete("/api/v1/student/sources/s-1", headers=AUTH)
        assert resp.status_code == 200
        assert resp.get_json()["files_removed"] == 1
        mock_del.assert_called_once_with("students/stu-1/s-1/1.jpg")


# ---------------------------------------------------------------------------
# Upload URLs
# ---------------------------------------------------------------------------


class TestUploadUrl:
    def test_requires_a_filename(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1",)
        resp = client.post("/api/v1/student/sources/s-1/upload-url", json={}, headers=AUTH)
        assert resp.status_code == 400

    def test_rejects_an_unsupported_file_type(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1",)
        resp = client.post(
            "/api/v1/student/sources/s-1/upload-url", json={"filename": "notes.exe"}, headers=AUTH
        )
        assert resp.status_code == 400

    @patch("blueprints.student.storage.get_student_upload_url")
    def test_path_is_built_from_the_authenticated_user(
        self, mock_url, client, student_cursor, cursor
    ):
        """A client cannot aim an upload at another student's prefix."""
        cursor.fetchone.return_value = ("s-1",)
        mock_url.return_value = {"signedURL": "https://example/upload", "token": "t"}
        resp = client.post(
            "/api/v1/student/sources/s-1/upload-url",
            json={"filename": "page1.jpg", "user_id_hint": "stu-2"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.get_json()["storage_path"] == "students/stu-1/s-1/page1.jpg"

    @patch("blueprints.student.storage.get_student_upload_url")
    def test_a_traversing_filename_cannot_escape_the_prefix(
        self, mock_url, client, student_cursor, cursor
    ):
        cursor.fetchone.return_value = ("s-1",)
        mock_url.return_value = {"signedURL": "https://example/upload", "token": "t"}
        resp = client.post(
            "/api/v1/student/sources/s-1/upload-url",
            json={"filename": "../../stu-2/evil.jpg"},
            headers=AUTH,
        )
        assert resp.status_code == 200
        assert resp.get_json()["storage_path"].startswith("students/stu-1/s-1/")

    def test_404_when_the_source_is_not_yours(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        resp = client.post(
            "/api/v1/student/sources/s-9/upload-url", json={"filename": "p.jpg"}, headers=AUTH
        )
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Registering pages
# ---------------------------------------------------------------------------


class TestRegisterPage:
    def test_rejects_a_storage_path_outside_the_callers_prefix(self, client, student_cursor):
        resp = client.post(
            "/api/v1/student/sources/s-1/pages",
            json={"storage_path": "students/stu-2/s-1/1.jpg", "page_no": 1},
            headers=AUTH,
        )
        assert resp.status_code == 403

    def test_requires_a_storage_path(self, client, student_cursor):
        resp = client.post("/api/v1/student/sources/s-1/pages", json={"page_no": 1}, headers=AUTH)
        assert resp.status_code == 400

    def test_rejects_a_non_numeric_page_no(self, client, student_cursor):
        resp = client.post(
            "/api/v1/student/sources/s-1/pages",
            json={"storage_path": "students/stu-1/s-1/1.jpg", "page_no": "first"},
            headers=AUTH,
        )
        assert resp.status_code == 400

    def test_rejects_an_out_of_range_page_no(self, client, student_cursor):
        resp = client.post(
            "/api/v1/student/sources/s-1/pages",
            json={"storage_path": "students/stu-1/s-1/1.jpg", "page_no": 0},
            headers=AUTH,
        )
        assert resp.status_code == 400

    def test_registers_a_page(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [("s-1",), ("pg-1", 1)]
        resp = client.post(
            "/api/v1/student/sources/s-1/pages",
            json={"storage_path": "students/stu-1/s-1/1.jpg", "page_no": 1},
            headers=AUTH,
        )
        assert resp.status_code == 201
        assert resp.get_json()["deduplicated"] is False

    def test_identical_image_is_deduplicated(self, client, student_cursor, cursor):
        """Spec §5.6: the same page is never processed twice."""
        cursor.fetchone.side_effect = [("s-1",), ("pg-existing", 3)]
        resp = client.post(
            "/api/v1/student/sources/s-1/pages",
            json={
                "storage_path": "students/stu-1/s-1/1.jpg",
                "page_no": 7,
                "image_hash": "abc123",
            },
            headers=AUTH,
        )
        assert resp.status_code == 200
        body = resp.get_json()
        assert body["deduplicated"] is True and body["page_no"] == 3


# ---------------------------------------------------------------------------
# PDF upload
# ---------------------------------------------------------------------------


def _pdf_bytes(pages=2, user_password=None):
    """A minimal real PDF, so pypdf's page count is exercised rather than mocked."""
    import pypdf

    writer = pypdf.PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=200, height=200)
    if user_password is not None:
        writer.encrypt(user_password, owner_password="owner", algorithm="AES-256")
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class TestPdfUpload:
    def test_requires_a_file(self, client, student_cursor):
        resp = client.post("/api/v1/student/sources/s-1/pdf", data={}, headers=AUTH)
        assert resp.status_code == 400

    def test_rejects_a_file_that_is_not_a_pdf(self, client, student_cursor):
        resp = client.post(
            "/api/v1/student/sources/s-1/pdf",
            data={"file": (io.BytesIO(b"just text"), "notes.pdf")},
            content_type="multipart/form-data",
            headers=AUTH,
        )
        assert resp.status_code == 400

    def _send(self, client, data, allowance=None):
        with patch("blueprints.student.usage.check_allowance", side_effect=allowance):
            return client.post(
                "/api/v1/student/sources/s-1/pdf",
                data={"file": (io.BytesIO(data), "lecture.pdf")},
                content_type="multipart/form-data",
                headers=AUTH,
            )

    @patch("blueprints.student.storage.upload_student_file")
    def test_creates_one_page_row_per_pdf_page(self, mock_upload, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1",)
        mock_upload.return_value = "students/stu-1/s-1/source.pdf"
        resp = self._send(client, _pdf_bytes(3))
        assert resp.status_code == 201
        assert resp.get_json()["page_count"] == 3
        assert resp.get_json()["pages_in_pdf"] == 3

    @patch("blueprints.student.storage.upload_student_file")
    def test_says_when_a_long_pdf_was_cut_short(self, mock_upload, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1",)
        mock_upload.return_value = "students/stu-1/s-1/source.pdf"
        body = self._send(client, _pdf_bytes(53)).get_json()
        assert (body["page_count"], body["pages_in_pdf"]) == (50, 53)

    @patch("blueprints.student.storage.upload_student_file", return_value=None)
    def test_reports_a_storage_failure(self, mock_upload, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1",)
        assert self._send(client, _pdf_bytes(1)).status_code == 502

    @patch("blueprints.student.storage.upload_student_file")
    def test_a_locked_pdf_says_so(self, mock_upload, client, student_cursor, cursor):
        cursor.fetchone.return_value = ("s-1",)
        resp = self._send(client, _pdf_bytes(2, user_password="secret"))
        assert resp.status_code == 400
        assert "locked with a password" in resp.get_json()["error"]
        mock_upload.assert_not_called()

    @patch("blueprints.student.storage.upload_student_file")
    def test_a_pdf_that_only_restricts_printing_is_accepted(
        self, mock_upload, client, student_cursor, cursor
    ):
        """Publishers do this often; the file opens with no password."""
        cursor.fetchone.return_value = ("s-1",)
        mock_upload.return_value = "students/stu-1/s-1/source.pdf"
        assert self._send(client, _pdf_bytes(2, user_password="")).status_code == 201

    @patch("blueprints.student.storage.upload_student_file")
    def test_over_the_daily_limit_nothing_is_stored(
        self, mock_upload, client, student_cursor, cursor
    ):
        from services.student.usage import UsageLimitExceeded

        cursor.fetchone.return_value = ("s-1",)
        over = UsageLimitExceeded("That would be 35 pages today", "daily", 30, 25)
        resp = self._send(client, _pdf_bytes(10), allowance=over)
        assert resp.status_code == 429
        assert resp.get_json()["error"] == "That would be 35 pages today"
        assert resp.get_json()["scope"] == "daily"
        mock_upload.assert_not_called()

    def test_a_pdf_bigger_than_a_whole_day_is_not_told_to_wait(
        self, client, student_cursor, cursor
    ):
        """'Resets at midnight' would be refused again tomorrow."""
        from services.student.usage import UsageLimitExceeded

        cursor.fetchone.return_value = ("s-1",)
        over = UsageLimitExceeded("Your limit resets at midnight UTC.", "daily", 30, 0)
        error = self._send(client, _pdf_bytes(42), allowance=over).get_json()["error"]
        assert "42 pages" in error and "30 a day" in error and "Split it" in error
        assert "midnight" not in error


# ---------------------------------------------------------------------------
# Serving page images
# ---------------------------------------------------------------------------


class TestPageImage:
    def test_image_without_a_token_is_refused(self, client):
        assert client.get("/api/v1/student/pages/pg-1/image").status_code == 403

    def test_image_with_a_bogus_token_is_refused(self, client):
        assert client.get("/api/v1/student/pages/pg-1/image?token=nonsense").status_code == 403

    def test_access_token_404s_for_an_unknown_page(self, client, student_cursor, cursor):
        cursor.fetchone.return_value = None
        assert (
            client.get("/api/v1/student/pages/pg-9/access-token", headers=AUTH).status_code == 404
        )

    def test_access_token_is_scoped_to_one_page(self, client, student_cursor, cursor):
        """A token minted for one page must not open another."""
        from core.auth import verify_media_token

        cursor.fetchone.return_value = ("students/stu-1/s-1/1_page.jpg", 1, "Read text")
        resp = client.get("/api/v1/student/pages/pg-1/access-token", headers=AUTH)
        assert resp.status_code == 200
        assert (resp.get_json()["kind"], resp.get_json()["text"]) == ("image", None)
        token = resp.get_json()["token"]
        assert verify_media_token(token, "student_page", "pg-1") is True
        assert verify_media_token(token, "student_page", "pg-2") is False

    def test_a_pdf_page_comes_with_its_text(self, client, student_cursor, cursor):
        """The file is the whole document, which an image view cannot show."""
        cursor.fetchone.return_value = ("students/stu-1/s-1/source.pdf", 12, "Net present value")
        body = client.get("/api/v1/student/pages/pg-1/access-token", headers=AUTH).get_json()
        assert (body["kind"], body["page_no"], body["text"]) == ("pdf", 12, "Net present value")

    @patch("blueprints.student._page_owner", return_value="stu-1")
    @patch("blueprints.student.storage.get_student_file_url")
    def test_valid_token_returns_a_signed_url(
        self, mock_url, mock_owner, client, student_cursor, cursor
    ):
        from core.auth import create_media_token

        cursor.fetchone.return_value = ("students/stu-1/s-1/1.jpg",)
        mock_url.return_value = "https://storage.example/signed"
        token = create_media_token("student_page", "pg-1")
        resp = client.get(f"/api/v1/student/pages/pg-1/image?token={token}")
        assert resp.status_code == 200
        assert resp.get_json()["url"] == "https://storage.example/signed"


class TestProfileDisplayName:
    """Regression: profiles were created with a null display_name.

    get_profile() seeded it from `g.name`, which require_auth has never set —
    only g.user_id, g.user_role, g.user_email and g.tenant_id. getattr() made
    the mistake silent, so the bug survived the whole test suite and was found
    by the first real call against production. require_auth now exposes the
    JWT's name claim as g.user_name.
    """

    def test_new_profile_is_seeded_with_the_users_name(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [None, ("p-new", "Adam", None, 20)]
        resp = client.get("/api/v1/student/profile", headers={**AUTH, "X-Test-User-Name": "Adam"})
        assert resp.status_code == 200
        insert = [
            c for c in cursor.execute.call_args_list if "INSERT INTO student_profiles" in str(c)
        ]
        assert insert, "no profile insert was issued"
        assert insert[0].args[1] == ("stu-1", "Adam")

    def test_a_missing_name_stores_null_not_empty_string(self, client, student_cursor, cursor):
        cursor.fetchone.side_effect = [None, ("p-new", None, None, 20)]
        resp = client.get("/api/v1/student/profile", headers=AUTH)
        assert resp.status_code == 200
        insert = [
            c for c in cursor.execute.call_args_list if "INSERT INTO student_profiles" in str(c)
        ]
        assert insert[0].args[1] == ("stu-1", None)
