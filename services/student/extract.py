"""
Extraction for AnalytIQ Mobile (spec §8.1, Phase 2).

Turns a student's uploaded pages into clean text with page numbers. There are
three paths, and which one runs is decided by what was actually uploaded rather
than by what the student said it was:

    PDF with a text layer   pypdf, page by page            no AI call at all
    page photos             one vision call per page       one call per page
    PDF without a text layer  one vision call for the PDF  one call per source

The first path matters more than it looks. A lecture deck exported to PDF — the
common case for the business and finance students this launches with — costs
nothing to extract, and extraction is the dominant cost of the whole product
(spec §5.6, docs/DECISIONS.md D-007). Checking for a text layer before reaching
for a model is the single largest saving available in Phase 2.

The third path sends the PDF itself to the model rather than rasterising pages
locally, which avoids adding PyMuPDF or poppler purely to turn pages into
images.

Nothing here writes to the database directly; the caller owns the transaction,
so one failed page cannot half-commit a source.
"""

import hashlib
import io
import logging

from services.student import provider

logger = logging.getLogger(__name__)

#: A page needs more than this many non-whitespace characters before its text
#: layer is believed. Scanned PDFs often carry a few stray characters — a
#: watermark, a page number from the scanner — which would otherwise read as a
#: text layer and produce a deck of almost-empty cards.
_MIN_TEXT_LAYER_CHARS = 40

#: Share of pages that must have a usable text layer before the whole PDF is
#: treated as digital. Below this it goes to the model, because a document
#: where most pages are images is a scan with a few typed pages, not a digital
#: document with a few photos.
_TEXT_LAYER_PAGE_RATIO = 0.5

#: Confidence recorded for text pulled straight out of a PDF. Not 1.0: the
#: text layer is exactly what the author embedded, which is usually right but
#: can carry ligature and column-order artefacts.
_TEXT_LAYER_CONFIDENCE = 0.95


def image_fingerprint(file_bytes):
    """Stable fingerprint for an uploaded page (spec §5.6).

    The same page uploaded twice is extracted once. SHA-256 of the bytes, so
    two different encodings of the same photo are *not* equal — this catches
    the real case (the student re-uploads the same file, or re-scans the same
    deck) without pretending to do perceptual matching.
    """
    return hashlib.sha256(file_bytes).hexdigest()


def pdf_page_texts(pdf_bytes):
    """Per-page text from a PDF's text layer. Returns a list, one entry per page.

    Entries are empty strings where a page has no text. Returns [] if the PDF
    cannot be parsed at all, which the caller treats as "try the model".
    """
    try:
        import pypdf

        reader = pypdf.PdfReader(io.BytesIO(pdf_bytes))
        texts = []
        for page in reader.pages:
            try:
                # Some fonts map to NUL, which Postgres text cannot hold: one
                # would fail the whole scan when the page is saved.
                texts.append((page.extract_text() or "").replace("\x00", "").strip())
            except Exception:
                # One unreadable page should not lose the other nineteen.
                logger.warning("Could not read text from a PDF page", exc_info=True)
                texts.append("")
        return texts
    except Exception:
        logger.warning("Could not parse PDF for text extraction", exc_info=True)
        return []


def has_usable_text_layer(page_texts):
    """True when enough pages carry real text to skip the model entirely."""
    if not page_texts:
        return False
    with_text = sum(
        1 for t in page_texts if len(t.replace(" ", "").strip()) >= _MIN_TEXT_LAYER_CHARS
    )
    return (with_text / len(page_texts)) >= _TEXT_LAYER_PAGE_RATIO


def fields_from_text_layer(text):
    """Shape raw PDF text like a model extraction, so storage sees one shape.

    Headings, formulas and tables are left empty rather than guessed at: the
    text layer gives no structure, and inventing structure here would be
    exactly the kind of made-up data spec §5.2 is written against. Phase 3's
    chunker works from page_text regardless.
    """
    clean = (text or "").strip()
    return {
        "page_text": clean,
        "headings": [],
        "formulas": [],
        "tables": [],
        "diagram_notes": "",
        "confidence": _TEXT_LAYER_CONFIDENCE if clean else 0.0,
    }


def extract_pdf_source(pdf_bytes, page_count):
    """Extract every page of a PDF. Returns (list_of_fields, meta).

    Tries the text layer first and only calls a model when there isn't one.
    The returned list is padded or trimmed to page_count so it lines up with
    the page rows created at upload.
    """
    page_texts = pdf_page_texts(pdf_bytes)

    if has_usable_text_layer(page_texts):
        logger.info("PDF has a text layer: %d pages extracted with no AI call", len(page_texts))
        fields = [fields_from_text_layer(t) for t in page_texts]
        meta = {
            "provider": "pypdf",
            "model": "text-layer",
            "tokens_in": 0,
            "tokens_out": 0,
            "prompt_version": None,
            "fell_back": False,
        }
    else:
        logger.info("PDF has no usable text layer: sending it to the model")
        fields, meta = provider.extract_pdf(pdf_bytes)

    return _fit_to_page_count(fields, page_count), meta


def _fit_to_page_count(fields, page_count):
    """Line results up with the page rows, so page_no never drifts.

    A model that returns too few pages leaves the rest flagged for the student
    rather than silently dropping them; too many are discarded.
    """
    if page_count is None or page_count <= 0:
        return fields
    if len(fields) < page_count:
        missing = page_count - len(fields)
        logger.warning("Extraction returned %d pages, expected %d", len(fields), page_count)
        fields = fields + [
            {
                "page_text": "",
                "headings": [],
                "formulas": [],
                "tables": [],
                "diagram_notes": "",
                "confidence": 0.0,
            }
            for _ in range(missing)
        ]
    elif len(fields) > page_count:
        logger.warning(
            "Extraction returned %d pages, expected %d; extra discarded", len(fields), page_count
        )
        fields = fields[:page_count]
    return fields


def extract_image_page(image_bytes, media_type):
    """Extract one page photo. Returns (fields, meta)."""
    return provider.extract_page(image_bytes, media_type)


def needs_review(fields, threshold):
    """True when a page should be flagged for the student to check (spec §8.1)."""
    return float(fields.get("confidence", 0.0)) < threshold
