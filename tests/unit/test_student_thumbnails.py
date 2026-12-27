"""
Page thumbnails (D-072): the picture itself, and the route that serves it.

Real images are decoded here. What matters is that a photo comes out small and
the right way up, and that nothing a student can upload — a damaged file, a
format we do not open, a small file that unpacks into gigabytes — costs more
than a 404.
"""

import io
import struct
import subprocess
import sys
import zlib
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from services.student import thumbs

AUTH = {"X-Test-User-ID": "stu-1", "X-Test-User-Role": "student"}
ROOT = Path(__file__).resolve().parents[2]
RED, BLUE = (220, 30, 30), (30, 30, 220)


def _photo(size=(1500, 2000), fmt="JPEG", orientation=None):
    """Red top half, blue bottom half, so the crop and rotation are visible."""
    img = Image.new("RGB", size, BLUE)
    img.paste(RED, (0, 0, size[0], size[1] // 2))
    out, extra = io.BytesIO(), {}
    if orientation:
        exif = Image.Exif()
        exif[0x0112] = orientation
        extra["exif"] = exif
    img.save(out, fmt, **extra)
    return out.getvalue()


def _open(data):
    return Image.open(io.BytesIO(data)).convert("RGB")


def _is(pixel, colour):
    return all(abs(a - b) < 40 for a, b in zip(pixel, colour))


class TestMakeThumbnail:
    @pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
    def test_a_page_photo_becomes_a_few_kilobytes(self, fmt):
        small = thumbs.make_thumbnail(_photo(fmt=fmt))
        assert _open(small).size == thumbs.THUMB_SIZE
        assert len(small) < 10_000

    def test_a_tall_page_shows_its_top_where_the_title_is(self):
        img = _open(thumbs.make_thumbnail(_photo(size=(800, 4000))))
        assert _is(img.getpixel((60, 5)), RED)
        assert _is(img.getpixel((60, 145)), RED), "cropped from the middle, not the top"

    def test_a_sideways_phone_photo_is_turned_upright(self):
        # Orientation 3 is upside down: the stored blue half is the real top.
        img = _open(thumbs.make_thumbnail(_photo(orientation=3)))
        assert _is(img.getpixel((60, 5)), BLUE)

    @pytest.mark.parametrize("data", [b"", b"not an image", _photo()[:400], b"%PDF-1.7 ..."])
    def test_a_file_that_is_not_a_picture_gives_none(self, data):
        assert thumbs.make_thumbnail(data) is None

    def test_formats_we_did_not_choose_are_not_decoded(self):
        assert thumbs.make_thumbnail(_photo(size=(50, 50), fmt="TIFF")) is None

    def test_the_reason_ci_may_ignore_the_pillow_flaw_still_holds(self):
        """CI ignores CVE-2026-137940 because nothing here reaches ImageMath.

        If this fails, take --ignore-vuln out of ci.yml or stop using it (D-072).
        """
        script = (
            "import io, sys; from PIL import Image; from services.student import thumbs\n"
            "for fmt in ('JPEG', 'PNG', 'WEBP'):\n"
            "    f = io.BytesIO(); Image.new('RGB', (300, 400)).save(f, fmt)\n"
            "    assert thumbs.make_thumbnail(f.getvalue())\n"
            "sys.exit('PIL.ImageMath' in sys.modules)"
        )
        assert subprocess.run([sys.executable, "-c", script], cwd=ROOT, timeout=60).returncode == 0
        ours = [ROOT / "app.py", ROOT / "config.py"]
        for folder in ("blueprints", "core", "repositories", "services", "workers"):
            ours += (ROOT / folder).rglob("*.py")
        assert len(ours) > 50
        assert [str(f) for f in ours if "ImageMath" in f.read_text(encoding="utf-8")] == []

    def test_a_small_file_that_unpacks_huge_is_refused_before_decoding(self):
        def chunk(kind, body):
            return (
                struct.pack(">I", len(body))
                + kind
                + body
                + struct.pack(">I", zlib.crc32(kind + body))
            )

        header = struct.pack(">IIBBBBB", 9000, 9000, 8, 2, 0, 0, 0)  # 81 megapixels
        bomb = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(b"\0"))
        with patch.object(thumbs.ImageOps, "exif_transpose") as decode:
            assert thumbs.make_thumbnail(bomb) is None
        decode.assert_not_called()


class TestThumbnailRoute:
    URL = "/api/v1/student/pages/pg-1/thumbnail"

    @pytest.fixture
    def cursor(self):
        cur = MagicMock()
        with patch("blueprints.student.student_cursor") as sc:
            sc.return_value.__enter__.return_value = cur
            sc.return_value.__exit__.return_value = False
            yield cur

    def test_needs_a_signed_in_student(self, client):
        assert client.get(self.URL).status_code in (401, 403)

    def test_serves_a_small_jpeg(self, client, cursor):
        cursor.fetchone.return_value = ("students/stu-1/s-1/1_page.jpg",)
        with patch("blueprints.student.storage.download_student_file", return_value=_photo()):
            resp = client.get(self.URL, headers=AUTH)
        assert resp.status_code == 200
        assert resp.mimetype == "image/jpeg"
        assert _open(resp.data).size == thumbs.THUMB_SIZE

    @pytest.mark.parametrize("row", [None, (None,), ("students/stu-1/s-1/source.pdf",)])
    def test_a_page_without_a_photo_is_a_404_and_downloads_nothing(self, client, cursor, row):
        cursor.fetchone.return_value = row
        with patch("blueprints.student.storage.download_student_file") as download:
            assert client.get(self.URL, headers=AUTH).status_code == 404
        download.assert_not_called()

    @pytest.mark.parametrize("stored, status", [(None, 502), (b"damaged", 404)])
    def test_an_unreadable_file_is_an_error_not_a_crash(self, client, cursor, stored, status):
        cursor.fetchone.return_value = ("students/stu-1/s-1/1_page.jpg",)
        with patch("blueprints.student.storage.download_student_file", return_value=stored):
            assert client.get(self.URL, headers=AUTH).status_code == status
