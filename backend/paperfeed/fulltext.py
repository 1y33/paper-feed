"""Full paper context: PDF cache, reflowed text extraction, outline and page images.

Text extraction keeps paragraphs (PyMuPDF block mode), dehyphenates line-wrapped words and
separates paragraphs with blank lines, carrying "=== Page N ===" markers so citations can name
a page. PDFs are cached under DATA_DIR/pdfs so outlines and page images do not re-download.
Scanned PDFs without a text layer yield empty text; page images still work for those.
"""

import io
import json
import logging
import math
import os
import re
import threading
import unicodedata
from abc import ABC, abstractmethod
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pymupdf

try:  # WebP page images; without Pillow we fall back to PNG
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

from .arxiv import ArxivSource, check_arxiv_id
from .errors import UpstreamError

logger = logging.getLogger(__name__)

_WHITESPACE = re.compile(r"[ \t]+")
_WORD = re.compile(r"[a-z0-9][a-z0-9\-]+")
_TEXT_FORMAT_VERSION = 3  # bump when extraction changes so old caches re-extract automatically


@dataclass(frozen=True, slots=True)
class OutlineEntry:
    level: int
    title: str
    page: int


@dataclass(frozen=True, slots=True)
class SectionSpan:
    """An outline section placed in the full document text."""

    level: int
    title: str
    page: int
    char_start: int
    char_end: int

    @property
    def chars(self) -> int:
        return self.char_end - self.char_start


@dataclass(frozen=True, slots=True)
class DocumentMatch:
    """One paragraph matching a full-text search."""

    page: int
    char_offset: int
    snippet: str
    score: float


class FullText:
    """Extracted text of one paper (one string per page) plus the PDF outline."""

    __slots__ = ("paper_id", "pages", "outline")

    def __init__(self, paper_id: str, pages: tuple[str, ...], outline: tuple[OutlineEntry, ...] = ()):
        self.paper_id = paper_id
        self.pages = pages
        self.outline = outline

    @property
    def page_count(self) -> int:
        return len(self.pages)

    def as_document(self, first_page: int | None = None, last_page: int | None = None) -> str:
        """Text with page markers, optionally limited to an inclusive 1-based page range."""
        start = 1 if first_page is None else first_page
        end = self.page_count if last_page is None else last_page
        return "\n\n".join(f"=== Page {number} ===\n{self.pages[number - 1]}" for number in range(start, end + 1))


class TextStore(ABC):
    """Where extracted full texts live. Filesystem by default; a blob store plugs in here."""

    @abstractmethod
    def get(self, paper_id: str) -> FullText | None:
        """Return the cached text, or None when absent or unreadable."""

    @abstractmethod
    def exists(self, paper_id: str) -> bool:
        """Cheap check for a cached text (no parsing)."""

    @abstractmethod
    def put(self, paper_id: str, full_text: FullText) -> None:
        """Store a text atomically; readers never see a partial file."""

    @abstractmethod
    def delete(self, paper_id: str) -> None:
        """Remove cached text if present."""


class FilesystemTextStore(TextStore):
    """One JSON file per paper under DATA_DIR/text, written via temp file + atomic replace."""

    def __init__(self, root: Path):
        self._root = root

    def _path(self, paper_id: str) -> Path:
        return self._root / (paper_id.replace("/", "_") + ".json")

    def exists(self, paper_id: str) -> bool:
        return self._path(paper_id).exists()

    def get(self, paper_id: str) -> FullText | None:
        path = self._path(paper_id)
        if not path.exists():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            if payload.get("version") != _TEXT_FORMAT_VERSION:
                path.unlink(missing_ok=True)  # older extraction format: re-extract from the PDF
                return None
            pages = tuple(str(page) for page in payload["pages"])
            outline = tuple(
                OutlineEntry(level=int(item["level"]), title=str(item["title"]), page=int(item["page"]))
                for item in payload.get("outline", [])
            )
        except (OSError, ValueError, KeyError, TypeError):
            logger.warning("discarding unreadable cached text for %s", paper_id)
            path.unlink(missing_ok=True)
            return None
        return FullText(paper_id=paper_id, pages=pages, outline=outline)

    def put(self, paper_id: str, full_text: FullText) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        target = self._path(paper_id)
        temporary = target.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        payload = json.dumps(
            {
                "version": _TEXT_FORMAT_VERSION,
                "paper_id": paper_id,
                "page_count": full_text.page_count,
                "pages": list(full_text.pages),
                "outline": [
                    {"level": entry.level, "title": entry.title, "page": entry.page} for entry in full_text.outline
                ],
            },
            ensure_ascii=False,
        )
        try:
            with open(temporary, "w", encoding="utf-8") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, paper_id: str) -> None:
        self._path(paper_id).unlink(missing_ok=True)


class PdfStore(ABC):
    """Where downloaded PDFs are cached so outlines and page images stay offline-fast."""

    @abstractmethod
    def exists(self, paper_id: str) -> bool:
        """Whether the PDF is cached."""

    @abstractmethod
    def get(self, paper_id: str) -> bytes | None:
        """Return the cached PDF bytes, or None."""

    @abstractmethod
    def put(self, paper_id: str, data: bytes) -> None:
        """Store the PDF atomically."""

    @abstractmethod
    def delete(self, paper_id: str) -> None:
        """Remove the cached PDF if present."""


class FilesystemPdfStore(PdfStore):
    """One PDF per paper under DATA_DIR/pdfs, written via temp file + atomic replace."""

    def __init__(self, root: Path):
        self._root = root

    def _path(self, paper_id: str) -> Path:
        return self._root / (paper_id.replace("/", "_") + ".pdf")

    def exists(self, paper_id: str) -> bool:
        return self._path(paper_id).exists()

    def get(self, paper_id: str) -> bytes | None:
        path = self._path(paper_id)
        if not path.exists():
            return None
        try:
            return path.read_bytes()
        except OSError:
            logger.warning("discarding unreadable cached PDF for %s", paper_id)
            path.unlink(missing_ok=True)
            return None

    def put(self, paper_id: str, data: bytes) -> None:
        self._root.mkdir(parents=True, exist_ok=True)
        target = self._path(paper_id)
        temporary = target.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, paper_id: str) -> None:
        self._path(paper_id).unlink(missing_ok=True)


def normalize_text(text: str) -> str:
    """Normalize extracted PDF text for ingestion.

    NFKC expands ligatures (fi/fl) and math alphabets (x/𝐶/ℓ) into plain letters, soft hyphens
    and replacement glyphs are dropped, control/private-use/unassigned characters and exotic
    spaces become plain spaces, and zero-width format characters disappear. Newlines and tabs
    are kept so paragraph structure survives.
    """
    normalized = unicodedata.normalize("NFKC", text).replace("\u00ad", "")
    out: list[str] = []
    for char in normalized:
        if char in "\n\t":
            out.append(char)
        elif char == "\ufffd":
            continue
        else:
            category = unicodedata.category(char)
            if category in ("Cc", "Co", "Cn", "Cs", "Zl", "Zp") or (category == "Zs" and char != " "):
                out.append(" ")
            elif category != "Cf":
                out.append(char)
    return "".join(out)


def _reflow_block(text: str) -> str:
    """Join wrapped lines of one block into a paragraph, dehyphenating split words."""
    lines = [line.strip() for line in normalize_text(text).splitlines() if line.strip()]
    combined = ""
    for line in lines:
        if not combined:
            combined = line
        elif combined.endswith("-") and len(combined) >= 2 and combined[-2].isalpha() and line[:1].islower():
            combined = combined[:-1] + line  # soft hyphen from a line wrap
        else:
            combined = f"{combined} {line}"
    return _WHITESPACE.sub(" ", combined).strip()


def _page_text(page: "pymupdf.Page") -> str:
    blocks = [block for block in page.get_text("blocks") if len(block) > 6 and block[6] == 0]
    paragraphs = [_reflow_block(str(block[4])) for block in blocks]
    return "\n\n".join(paragraph for paragraph in paragraphs if paragraph)


def _outline(document: "pymupdf.Document") -> tuple[OutlineEntry, ...]:
    entries: list[OutlineEntry] = []
    for level, title, page in document.get_toc(simple=True):
        clean_title = " ".join(normalize_text(str(title)).split())
        page_number = int(page)
        if clean_title and page_number >= 1:
            entries.append(OutlineEntry(level=int(level), title=clean_title, page=page_number))
    return tuple(entries)


def document_layout(full_text: FullText) -> tuple[str, list[tuple[int, int]]]:
    """The full document string (all pages, as as_document() builds it) and each page's (start, end)."""
    parts: list[str] = []
    offsets: list[tuple[int, int]] = []
    cursor = 0
    for number, page in enumerate(full_text.pages, start=1):
        block = f"=== Page {number} ===\n{page}"
        offsets.append((cursor, cursor + len(block)))
        parts.append(block)
        cursor += len(block) + 2  # blank line between pages
    return "\n\n".join(parts), offsets


def section_spans(full_text: FullText) -> tuple[SectionSpan, ...]:
    """Place each bookmark section in the document text; parents include their subsections."""
    entries = full_text.outline
    if not entries:
        return ()
    document, offsets = document_layout(full_text)
    lower = document.lower()
    starts: list[int] = []
    for entry in entries:
        start = offsets[-1][0] if offsets else 0
        page_index = entry.page - 1
        if 0 <= page_index < len(offsets):
            page_start, page_end = offsets[page_index]
            start = page_start
            title = entry.title.lower()
            position = lower.find(title, page_start, page_end)
            if position < 0:
                words = title.split()
                if len(words) > 1:
                    position = lower.find(" ".join(words[:2]), page_start, page_end)
            if position >= 0:
                line_start = document.rfind("\n", page_start, position)
                start = page_start if line_start < 0 else line_start + 1
        if starts and start < starts[-1]:
            start = starts[-1]  # keep headings monotonic
        starts.append(start)
    spans: list[SectionSpan] = []
    for index, entry in enumerate(entries):
        end = len(document)
        for later in range(index + 1, len(entries)):
            if entries[later].level <= entry.level:
                end = max(starts[later], starts[index])
                break
        spans.append(
            SectionSpan(
                level=entry.level,
                title=entry.title,
                page=entry.page,
                char_start=starts[index],
                char_end=end,
            )
        )
    return tuple(spans)


def find_section(full_text: FullText, name: str) -> SectionSpan | None:
    """Exact (case-insensitive) outline title first, then substring match."""
    wanted = " ".join(name.strip().lower().split())
    if not wanted:
        return None
    spans = section_spans(full_text)
    for span in spans:
        if span.title.lower() == wanted:
            return span
    for span in spans:
        if wanted in span.title.lower():
            return span
    return None


def page_range_for_span(full_text: FullText, span: SectionSpan) -> tuple[int, int]:
    """First and last 1-based page covered by a section span."""
    _, offsets = document_layout(full_text)
    first_page = len(offsets)
    last_page = 1
    for page_number, (start, end) in enumerate(offsets, start=1):
        content_start = start + len(f"=== Page {page_number} ===\n")
        if end > span.char_start and content_start < span.char_end:
            first_page = min(first_page, page_number)
            last_page = max(last_page, page_number)
    if first_page > last_page:
        fallback = max(1, min(span.page, max(full_text.page_count, 1)))
        return fallback, fallback
    return first_page, last_page


def _paragraphs(full_text: FullText) -> list[tuple[int, int, str]]:
    """(page, absolute char offset, paragraph) for every non-empty paragraph."""
    document, offsets = document_layout(full_text)
    paragraphs: list[tuple[int, int, str]] = []
    for page_number, (page_start, page_end) in enumerate(offsets, start=1):
        marker = f"=== Page {page_number} ===\n"
        cursor = page_start + len(marker)
        for paragraph in full_text.pages[page_number - 1].split("\n\n"):
            paragraph = paragraph.strip()
            if not paragraph:
                continue
            position = document.find(paragraph, cursor, page_end)
            if position < 0:
                position = cursor
            paragraphs.append((page_number, position, paragraph))
            cursor = position + len(paragraph)
    return paragraphs


def _snippet(paragraph: str, anchor: int) -> str:
    start = max(0, anchor - 140)
    end = min(len(paragraph), anchor + 200)
    text = paragraph[start:end]
    if start > 0:
        text = "…" + text
    if end < len(paragraph):
        text = text + "…"
    return text


def search_document(
    full_text: FullText, query: str, *, limit: int = 5, stopwords: frozenset[str] = frozenset()
) -> list[DocumentMatch]:
    """Rank paragraphs by idf-weighted query term overlap (+ exact phrase bonus).

    Matches carry the paragraph's absolute char offset, so callers can continue with
    read_paper(char_offset=...). Empty query or no matches returns [].
    """
    terms = [term for term in _WORD.findall(query.lower()) if len(term) > 1 and term not in stopwords]
    if not terms:
        return []
    paragraphs = _paragraphs(full_text)
    if not paragraphs:
        return []
    tokenized = [set(_WORD.findall(paragraph.lower())) for _, _, paragraph in paragraphs]
    frequency: Counter[str] = Counter()
    for tokens in tokenized:
        for term in tokens:
            frequency[term] += 1
    total = len(paragraphs)
    phrase = " ".join(query.lower().split())
    matches: list[DocumentMatch] = []
    for (page, offset, paragraph), tokens in zip(paragraphs, tokenized, strict=True):
        score = sum(math.log(1 + total / frequency.get(term, total)) for term in terms if term in tokens)
        lower_paragraph = paragraph.lower()
        phrase_position = lower_paragraph.find(phrase) if len(phrase) > 2 else -1
        if phrase_position >= 0:
            score += 1.5
            anchor = phrase_position
        else:
            positions = [lower_paragraph.find(term) for term in terms if term in lower_paragraph]
            anchor = min(positions) if positions else 0
        if score <= 0:
            continue
        matches.append(
            DocumentMatch(
                page=page,
                char_offset=offset,
                snippet=_snippet(paragraph, anchor),
                score=round(score, 3),
            )
        )
    matches.sort(key=lambda match: (-match.score, match.char_offset))
    return matches[:limit]


def extract_document(paper_id: str, pdf: bytes) -> FullText:
    """Paragraph-reflowed text of every page plus the PDF outline; raises UpstreamError on bad PDFs."""
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as document:
            pages = tuple(_page_text(page) for page in document)
            outline = _outline(document)
    except Exception as error:  # noqa: BLE001 - pymupdf raises several error types
        raise UpstreamError(f"could not read PDF for {paper_id}: {error}") from error
    return FullText(paper_id=paper_id, pages=pages, outline=outline)


def render_page_image(pdf: bytes, page_number: int, *, dpi: int, quality: int = 82) -> tuple[bytes, str, int]:
    """Render one 1-based page to WebP (PNG without Pillow): returns (bytes, media type, page count)."""
    try:
        with pymupdf.open(stream=pdf, filetype="pdf") as document:
            page_count = document.page_count
            if page_number < 1 or page_number > page_count:
                raise ValueError(f"page {page_number} is out of range 1..{page_count}")
            pixmap = document[page_number - 1].get_pixmap(dpi=dpi)  # RGB, no alpha
            if Image is None:
                return pixmap.tobytes("png"), "image/png", page_count
            buffer = io.BytesIO()
            Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples).save(
                buffer, "WEBP", quality=quality, method=4
            )
            return buffer.getvalue(), "image/webp", page_count
    except ValueError:
        raise
    except Exception as error:  # noqa: BLE001 - pymupdf raises several error types
        raise UpstreamError(f"could not render page {page_number}: {error}") from error


class FullTextService:
    """Downloads, extracts and caches full paper text, PDFs and page images.

    Per-paper re-entrant locks deduplicate concurrent reads and downloads, so several agents
    (or Pi + Fabric) asking for the same paper trigger one arXiv download.
    """

    def __init__(self, *, store: TextStore, pdf_store: PdfStore, arxiv: ArxivSource):
        self._store = store
        self._pdf_store = pdf_store
        self._arxiv = arxiv
        self._locks: dict[str, threading.RLock] = {}
        self._locks_guard = threading.Lock()

    def get(self, paper_id: str, *, refresh: bool = False) -> FullText:
        """Cached full text, extracting from the cached/downloaded PDF on a miss."""
        check_arxiv_id(paper_id)
        if not refresh:
            cached = self._store.get(paper_id)
            if cached is not None:
                return cached
        with self._lock_for(paper_id):
            if not refresh:
                cached = self._store.get(paper_id)
                if cached is not None:
                    return cached
            pdf = self.pdf(paper_id, refresh=refresh)
            full_text = extract_document(paper_id, pdf)
            self._store.put(paper_id, full_text)
            return full_text

    def pdf(self, paper_id: str, *, refresh: bool = False) -> bytes:
        """Cached PDF bytes, downloading from arXiv on a miss."""
        check_arxiv_id(paper_id)
        if not refresh:
            cached = self._pdf_store.get(paper_id)
            if cached is not None:
                return cached
        with self._lock_for(paper_id):
            if not refresh:
                cached = self._pdf_store.get(paper_id)
                if cached is not None:
                    return cached
            pdf = self._arxiv.fetch_pdf(paper_id)
            self._pdf_store.put(paper_id, pdf)
            return pdf

    def render_page(self, paper_id: str, page_number: int, *, dpi: int = 110) -> tuple[bytes, str, int]:
        """Render a 1-based page of the paper's PDF: returns (image bytes, media type, page count)."""
        check_arxiv_id(paper_id)
        pdf = self.pdf(paper_id)
        return render_page_image(pdf, page_number, dpi=dpi)

    def delete(self, paper_id: str) -> None:
        self._store.delete(paper_id)
        self._pdf_store.delete(paper_id)

    def is_cached(self, paper_id: str) -> bool:
        return self._store.exists(paper_id)

    def _lock_for(self, paper_id: str) -> threading.RLock:
        with self._locks_guard:
            lock = self._locks.get(paper_id)
            if lock is None:
                lock = self._locks[paper_id] = threading.RLock()
            return lock
