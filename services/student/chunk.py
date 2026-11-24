"""
Chunking a source into topic-sized passages (spec §8.2).

Generation runs one model call per chunk, so chunking decides both the cost of
a scan and the quality of what comes out of it. Two properties matter:

* **A chunk is a topic, not a slice.** A card generated from half a definition
  is worse than no card. Pages are grouped by heading where Phase 2's
  extraction found one, and only split mid-page when a single page is larger
  than a chunk on its own.

* **A chunk knows which pages it covers.** That is what makes regeneration
  proportional: when a student corrects page 7, only the chunks overlapping
  page 7 are generated again, not the other nineteen pages.

The paragraph-snapping splitter and the Jaccard dedupe below are adapted from
``services/exercise_generator``, which has run them against real lecture PDFs
for the professor product. They are copied rather than imported: they are
private helpers of a module that is mid-fix behind FEATURE_PDF_CHUNKING, and
reaching into another module's privates to save thirty lines would couple the
student pipeline to a file nobody should need to touch again.
"""

import logging
import re

logger = logging.getLogger(__name__)

#: Target chunk size. Roughly the spec's ~1,500 words, in characters because
#: that is what the splitter works in and what bounds the request.
CHUNK_CHARS = 9000

#: Overlap between consecutive chunks cut from one oversized page, so a
#: definition straddling the boundary is not lost from both sides.
CHUNK_OVERLAP = 600

#: How far back to look for a paragraph break rather than cutting mid-sentence.
BOUNDARY_LOOKBACK = 300

#: A chunk below this is not worth a model call on its own; it is folded into
#: the next one even across a heading.
MIN_CHUNK_CHARS = 400

#: Jaccard word-overlap at or above this counts as a duplicate. Items from
#: overlapping chunks otherwise arrive twice.
DEDUPE_THRESHOLD = 0.6


class Chunk:
    """One passage to generate from, and the pages it came from."""

    __slots__ = ("text", "page_ids", "heading", "index")

    def __init__(self, text, page_ids, heading=None, index=0):
        self.text = text
        self.page_ids = list(page_ids)
        self.heading = heading
        self.index = index

    def __repr__(self):  # pragma: no cover - debugging aid
        return f"<Chunk {self.index} pages={len(self.page_ids)} chars={len(self.text)}>"


def split_with_offsets(
    text, chunk_size=CHUNK_CHARS, overlap=CHUNK_OVERLAP, boundary_lookback=BOUNDARY_LOOKBACK
):
    """Split text into overlapping (start, end) pairs covering all of it.

    Cuts are snapped back to the nearest paragraph break within
    ``boundary_lookback`` characters, so a chunk rarely ends mid-sentence.
    Adapted from services/exercise_generator._split_into_chunks_with_offsets.
    """
    if not text:
        return []
    n = len(text)
    if n <= chunk_size:
        return [(0, n)]

    offsets = []
    start = 0
    while start < n:
        raw_end = min(start + chunk_size, n)
        end = raw_end
        if raw_end < n:
            lookback_start = max(start, raw_end - boundary_lookback)
            snap = text.rfind("\n\n", lookback_start, raw_end)
            if snap > start:
                end = snap
        offsets.append((start, end))
        if end >= n:
            break
        next_start = end - overlap
        if next_start <= start:  # guard against zero/negative progress
            next_start = end
        start = next_start
    return offsets


def jaccard(text_a, text_b):
    """Word-overlap similarity in [0, 1]. Deterministic, no model call."""
    words_a = set(re.findall(r"[a-z0-9]+", (text_a or "").lower()))
    words_b = set(re.findall(r"[a-z0-9]+", (text_b or "").lower()))
    if not words_a or not words_b:
        return 0.0
    return len(words_a & words_b) / len(words_a | words_b)


def dedupe(items, key, threshold=DEDUPE_THRESHOLD):
    """Drop near-duplicates, keeping the first of each group.

    ``key`` maps an item to the text to compare. Chunks overlap, so the same
    definition can be seen twice; without this the student gets the same card
    twice and reviews it twice.
    """
    kept, kept_texts = [], []
    for item in items:
        text = key(item)
        if any(jaccard(text, seen) >= threshold for seen in kept_texts):
            continue
        kept.append(item)
        kept_texts.append(text)
    return kept


def _page_heading(page):
    """First heading on a page, if Phase 2's extraction found one."""
    headings = page.get("headings") or []
    if isinstance(headings, list) and headings:
        first = str(headings[0]).strip()
        return first or None
    return None


def build_chunks(pages, chunk_chars=CHUNK_CHARS):
    """Group pages into chunks. Returns a list of Chunk.

    ``pages`` is an ordered list of dicts with id, page_no, extracted_text and
    headings — the shape the pages come back from the database in.

    A new chunk starts at a page that carries a heading, unless the chunk so
    far is too small to be worth its own call. A page larger than a chunk on
    its own is split internally, with every piece attributed to that page.
    """
    chunks = []
    buf_text, buf_pages, buf_heading = [], [], None

    def flush():
        nonlocal buf_text, buf_pages, buf_heading
        if not buf_text:
            return
        text = "\n\n".join(buf_text).strip()
        if text:
            chunks.append(Chunk(text, buf_pages, buf_heading, len(chunks)))
        buf_text, buf_pages, buf_heading = [], [], None

    for page in pages:
        text = (page.get("extracted_text") or "").strip()
        if not text:
            continue
        page_id = page.get("id")
        heading = _page_heading(page)
        current_len = sum(len(t) for t in buf_text)

        # A heading starts a new topic — but only once the current chunk is
        # substantial, so a deck of title slides does not become one call each.
        if heading and current_len >= MIN_CHUNK_CHARS:
            flush()
            current_len = 0

        if len(text) > chunk_chars:
            # One page bigger than a chunk: flush what we have, then split the
            # page itself. Every piece still belongs to this page.
            flush()
            for start, end in split_with_offsets(text, chunk_chars):
                piece = text[start:end].strip()
                if piece:
                    chunks.append(Chunk(piece, [page_id], heading, len(chunks)))
            continue

        if current_len + len(text) > chunk_chars:
            flush()

        buf_text.append(text)
        buf_pages.append(page_id)
        if buf_heading is None:
            buf_heading = heading

    flush()
    logger.info("Built %d chunk(s) from %d page(s)", len(chunks), len(pages))
    return chunks


def chunks_for_pages(chunks, page_ids):
    """The chunks overlapping any of *page_ids*.

    This is what keeps regeneration proportional to the edit: correcting one
    page regenerates the chunks that page is part of, not the whole source.
    """
    wanted = set(page_ids or [])
    if not wanted:
        return []
    return [c for c in chunks if wanted.intersection(c.page_ids)]
