"""
tests/unit/test_student_extract.py — the three extraction paths (spec §8.1).

The property worth protecting here is cost. A PDF with a text layer must never
reach a model: extraction is the dominant cost of the product, and a lecture
deck exported to PDF is the common case for the first audience. The test for
that asserts the provider is *not called*, which is the only way to state it.
"""

import io

import pytest

from services.student import extract, provider


def _text_pdf(pages_text):
    """A valid single- or multi-page PDF with a real text layer.

    Hand-built with a correct xref and %%EOF: pypdf rejects a truncated PDF, so
    an approximate fixture would silently test the scanned path instead of the
    text-layer one — which is exactly the distinction under test.
    """
    objs = []
    n = len(pages_text)
    kids = " ".join(f"{3 + 2 * i} 0 R" for i in range(n))
    objs.append(b"<</Type/Catalog/Pages 2 0 R>>")
    objs.append(f"<</Type/Pages/Kids[{kids}]/Count {n}>>".encode())
    font_num = 3 + 2 * n
    for i, txt in enumerate(pages_text):
        content = f"BT /F1 12 Tf 40 700 Td ({txt}) Tj ET".encode()
        objs.append(
            f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Contents {4 + 2 * i} 0 R"
            f"/Resources<</Font<</F1 {font_num} 0 R>>>>>>".encode()
        )
        objs.append(
            b"<</Length " + str(len(content)).encode() + b">>stream\n" + content + b"\nendstream"
        )
    objs.append(b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>")

    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj".encode() + body + b"endobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer<</Size {len(objs) + 1}/Root 1 0 R>>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(out)


def _blank_pdf(n):
    """A PDF with pages but no text — stands in for a scan."""
    import pypdf

    writer = pypdf.PdfWriter()
    for _ in range(n):
        writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


NPV = "Net Present Value discounts future cash flows to today at a required rate of return."
IRR = "Internal Rate of Return is the discount rate at which NPV equals zero for a project."


class TestTextLayerDetection:
    def test_a_real_text_layer_is_found(self):
        assert extract.has_usable_text_layer(extract.pdf_page_texts(_text_pdf([NPV, IRR])))

    def test_blank_pages_are_not_a_text_layer(self):
        assert not extract.has_usable_text_layer(extract.pdf_page_texts(_blank_pdf(3)))

    def test_a_stray_watermark_is_not_a_text_layer(self):
        """Scanners stamp a few characters on an image page; that is not text."""
        assert not extract.has_usable_text_layer(["Page 1", "Page 2", "Page 3"])

    def test_characters_the_database_cannot_hold_are_dropped(self):
        """Some fonts map to NUL; one in a page would fail the whole scan."""
        assert extract.pdf_page_texts(_text_pdf([r"Net\000present value"])) == ["Netpresent value"]

    def test_an_unparseable_pdf_yields_no_pages(self):
        assert extract.pdf_page_texts(b"not a pdf at all") == []

    def test_an_unparseable_pdf_is_not_a_text_layer(self):
        """Degrades to the model rather than throwing."""
        assert not extract.has_usable_text_layer(extract.pdf_page_texts(b"garbage"))


class TestTextLayerPathIsFree:
    def test_a_text_layer_pdf_never_calls_a_model(self, monkeypatch):
        """The single biggest cost saving in Phase 2, stated as a test."""

        def explode(*_a, **_k):
            raise AssertionError("a text-layer PDF must not reach a model")

        monkeypatch.setattr(provider, "extract_pdf", explode)
        fields, meta = extract.extract_pdf_source(_text_pdf([NPV, IRR]), page_count=2)

        assert meta["provider"] == "pypdf"
        assert meta["tokens_in"] == 0 and meta["tokens_out"] == 0
        assert "Net Present Value" in fields[0]["page_text"]
        assert "Internal Rate of Return" in fields[1]["page_text"]

    def test_text_layer_pages_are_not_flagged_for_review(self):
        fields, _ = extract.extract_pdf_source(_text_pdf([NPV, IRR]), page_count=2)
        assert all(not extract.needs_review(f, 0.7) for f in fields)

    def test_text_layer_structure_is_left_empty_not_invented(self):
        """A text layer carries no headings or formulas; guessing them would be
        exactly the made-up data spec §5.2 exists to prevent."""
        fields, _ = extract.extract_pdf_source(_text_pdf([NPV]), page_count=1)
        assert fields[0]["headings"] == [] and fields[0]["formulas"] == []


class TestScannedPath:
    def test_a_scanned_pdf_goes_to_the_model(self, monkeypatch):
        seen = {}

        def fake(pdf_bytes):
            seen["called"] = True
            return (
                [extract.fields_from_text_layer("scanned one")],
                {"provider": "gemini", "model": "m", "tokens_in": 10, "tokens_out": 5},
            )

        monkeypatch.setattr(provider, "extract_pdf", fake)
        _fields, meta = extract.extract_pdf_source(_blank_pdf(1), page_count=1)
        assert seen.get("called") and meta["provider"] == "gemini"

    def test_a_short_response_is_padded_so_page_numbers_do_not_drift(self, monkeypatch):
        monkeypatch.setattr(
            provider,
            "extract_pdf",
            lambda b: (
                [extract.fields_from_text_layer("one")],
                {"provider": "gemini", "model": "m", "tokens_in": 1, "tokens_out": 1},
            ),
        )
        fields, _ = extract.extract_pdf_source(_blank_pdf(3), page_count=3)
        assert len(fields) == 3
        # The invented pages are flagged, not passed off as read.
        assert fields[1]["confidence"] == 0.0 and fields[2]["confidence"] == 0.0

    def test_an_over_long_response_is_trimmed(self, monkeypatch):
        monkeypatch.setattr(
            provider,
            "extract_pdf",
            lambda b: (
                [extract.fields_from_text_layer(f"p{i}") for i in range(5)],
                {"provider": "gemini", "model": "m", "tokens_in": 1, "tokens_out": 1},
            ),
        )
        fields, _ = extract.extract_pdf_source(_blank_pdf(2), page_count=2)
        assert len(fields) == 2


class TestFingerprint:
    def test_identical_bytes_match(self):
        assert extract.image_fingerprint(b"page") == extract.image_fingerprint(b"page")

    def test_different_bytes_differ(self):
        assert extract.image_fingerprint(b"page") != extract.image_fingerprint(b"pagf")

    def test_it_is_a_sha256_hex_digest(self):
        fp = extract.image_fingerprint(b"x")
        assert len(fp) == 64 and all(c in "0123456789abcdef" for c in fp)


class TestReviewFlag:
    @pytest.mark.parametrize(
        "confidence,flagged", [(0.0, True), (0.69, True), (0.7, False), (0.95, False)]
    )
    def test_threshold(self, confidence, flagged):
        assert extract.needs_review({"confidence": confidence}, 0.7) is flagged
