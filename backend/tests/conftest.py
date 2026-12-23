"""Shared test fixtures: temporary settings, a fake arXiv source and a minimal PDF."""

import pymupdf
import pytest

from paperfeed.arxiv import ArxivSource
from paperfeed.models import ArxivEntry
from paperfeed.settings import Settings, load_settings


class FakeArxiv(ArxivSource):
    """In-memory arXiv stand-in: records queries, returns canned entries, can fail on demand."""

    def __init__(self) -> None:
        self.entries: list[ArxivEntry] = []
        self.recommended: list[ArxivEntry] = []
        self.catalog: dict[str, ArxivEntry] = {}
        self.pdf: bytes = b""
        self.fail_search = False
        self.fail_search_on: set[str] = set()
        self.fail_recommendations = False
        self.fail_fetch_entry = False
        self.search_calls: list[dict[str, object]] = []

    def search(self, query, max_results=50, *, sort="submittedDate", start=0):
        self.search_calls.append({"query": query, "max_results": max_results, "sort": sort, "start": start})
        if self.fail_search or any(token in query for token in self.fail_search_on):
            raise RuntimeError("arxiv unavailable")
        return list(self.entries)

    def fetch_entry(self, paper_id):
        if self.fail_fetch_entry:
            raise RuntimeError("arxiv unavailable")
        return self.catalog.get(paper_id)

    def fetch_pdf(self, paper_id):
        if not self.pdf:
            raise RuntimeError("no pdf")
        return self.pdf

    def recommendations(self, paper_id, limit=30):
        if self.fail_recommendations:
            raise RuntimeError("rate limited")
        return list(self.recommended)


def entry(
    paper_id="2401.12345",
    title="Triton kernel fusion on GPUs",
    summary="cuda kernel optimization in a tensor compiler",
    published="2026-11-01T00:00:00Z",
    categories=("cs.DC",),
    authors=("Ada Lovelace",),
) -> ArxivEntry:
    return ArxivEntry(
        id=paper_id,
        title=title,
        summary=summary,
        authors=authors,
        published=published,
        updated=published,
        categories=categories,
    )


def sample_pdf() -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "Sample paper first page")
    return document.tobytes()


def text_pdf(pages: list[str], *, toc: list[list] | None = None) -> bytes:
    """A multi-page PDF whose extractable text is the given paragraphs."""
    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        y = 72.0
        for line in text.splitlines() or [""]:
            page.insert_text((72, y), line)
            y += 12.0
    if toc:
        document.set_toc(toc)
    return document.tobytes()


def make_settings(tmp_path, **overrides: str) -> Settings:
    environment = {
        "DATA_DIR": str(tmp_path / "data"),
        "STATIC_DIR": str(tmp_path / "no-static"),
        "THUMB_PREFETCH": "0",
        "BACKFILL_SINCE": "0",
        "ARXIV_MIN_INTERVAL_SECONDS": "0",
        "FETCH_RETRY_DELAY_SECONDS": "0",
    }
    environment.update(overrides)
    return load_settings(environment)


@pytest.fixture
def fake_arxiv() -> FakeArxiv:
    return FakeArxiv()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return make_settings(tmp_path)
