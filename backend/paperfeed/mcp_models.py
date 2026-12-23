"""Typed response schemas for the paper-feed MCP tools (they become the MCP output schemas)."""

from pydantic import BaseModel, Field

from .models import FetchedPaper, Paper


class PaperState(BaseModel):
    """The user's interaction state for one paper."""

    saved: bool = Field(default=False, description="On the saved reading list")
    read: bool = Field(default=False, description="Marked as read in the reading list")
    vote: int = Field(default=0, description="1 = liked, -1 = disliked/hidden, 0 = no vote")
    seen: bool = Field(default=False, description="The abstract was opened before")
    note: str = Field(default="", description="The user's note about the paper")


def _state(paper: Paper) -> PaperState:
    return PaperState(saved=paper.saved, read=paper.read, vote=paper.vote, seen=paper.seen, note=paper.note)


class PaperSummary(BaseModel):
    """One paper in a list: enough to triage. Use get_paper or read_paper for depth."""

    id: str = Field(description="arXiv id without version, e.g. 2401.12345")
    title: str = Field(description="Paper title")
    authors: list[str] = Field(description="First authors (up to 10)")
    author_count: int = Field(description="Total number of authors")
    published: str = Field(description="arXiv submission timestamp, ISO 8601")
    categories: list[str] = Field(description="arXiv category codes, e.g. cs.DC")
    score: int = Field(description="GPU-domain relevance score; higher is more on-topic")
    keywords: list[str] = Field(description="Saved keywords that found the paper; empty for live results")
    state: PaperState | None = Field(
        default=None, description="User state; present for papers in the local library"
    )
    rank: float | None = Field(default=None, description="For-you rank (higher comes first); only set by get_feed")
    why: list[str] | None = Field(default=None, description="Ranking reasons; only set by get_feed")
    abstract: str | None = Field(default=None, description="Abstract when include_abstract=true, otherwise null")

    @classmethod
    def from_paper(
        cls,
        paper: Paper,
        *,
        include_abstract: bool = False,
        rank: float | None = None,
        why: tuple[str, ...] | None = None,
    ) -> "PaperSummary":
        return cls(
            id=paper.id,
            title=paper.title,
            authors=list(paper.authors[:10]),
            author_count=len(paper.authors),
            published=paper.published,
            categories=list(paper.categories),
            score=paper.score,
            keywords=list(paper.keywords),
            state=_state(paper),
            rank=rank,
            why=list(why) if why is not None else None,
            abstract=paper.summary if include_abstract else None,
        )

    @classmethod
    def from_fetched(cls, paper: FetchedPaper, *, include_abstract: bool = False) -> "PaperSummary":
        entry = paper.entry
        return cls(
            id=entry.id,
            title=entry.title,
            authors=list(entry.authors[:10]),
            author_count=len(entry.authors),
            published=entry.published,
            categories=list(entry.categories),
            score=paper.score,
            keywords=[],
            abstract=entry.summary if include_abstract else None,
        )


class PaperList(BaseModel):
    """One page of papers; pass next_offset back as offset to continue."""

    papers: list[PaperSummary] = Field(description="Papers in this page")
    count: int = Field(description="Number of papers in this page")
    offset: int = Field(description="Offset of the first paper in this page")
    limit: int = Field(description="Page size that was requested")
    has_more: bool = Field(description="True when more papers exist after this page")
    next_offset: int | None = Field(
        description="Offset to request the next page; null when there are no more results"
    )


class PaperDetail(BaseModel):
    """One paper with full abstract, links and user state."""

    id: str = Field(description="arXiv id without version")
    title: str
    authors: list[str]
    published: str = Field(description="arXiv submission timestamp, ISO 8601")
    categories: list[str]
    score: int = Field(description="GPU-domain relevance score")
    keywords: list[str] = Field(description="Saved keywords that found the paper")
    state: PaperState
    abstract: str
    abs_url: str = Field(description="arXiv abstract page")
    pdf_url: str = Field(description="arXiv PDF")
    in_library: bool = Field(description="False when metadata was fetched live from arXiv and not stored")
    full_text_cached: bool = Field(description="True when read_paper can answer without downloading the PDF again")

    @classmethod
    def from_paper(cls, paper: Paper, *, in_library: bool, full_text_cached: bool) -> "PaperDetail":
        return cls(
            id=paper.id,
            title=paper.title,
            authors=list(paper.authors),
            published=paper.published,
            categories=list(paper.categories),
            score=paper.score,
            keywords=list(paper.keywords),
            state=_state(paper),
            abstract=paper.summary,
            abs_url=f"https://arxiv.org/abs/{paper.id}",
            pdf_url=f"https://arxiv.org/pdf/{paper.id}",
            in_library=in_library,
            full_text_cached=full_text_cached,
        )


class PaperTextChunk(BaseModel):
    """A slice of a paper's reflowed PDF text; read the rest with next_char_offset."""

    paper_id: str
    title: str | None = Field(description="Title when the paper is in the local library")
    page_count: int = Field(description="Number of pages in the PDF")
    section: str | None = Field(
        default=None, description="Section title when read via section=..., otherwise null"
    )
    first_page: int = Field(description="First page of the selected range (1-based)")
    last_page: int = Field(description="Last page of the selected range (1-based, inclusive)")
    total_chars: int = Field(description="Length of the text in the selected range (section or pages)")
    char_offset: int = Field(description="Offset of the first character in this chunk")
    text: str = Field(
        description=("Reflowed text with '=== Page N ===' markers; empty for scanned/image-only PDFs")
    )
    truncated: bool = Field(description="True when more text remains after this chunk")
    next_char_offset: int | None = Field(description="Pass as char_offset to read the next chunk; null at the end")
    from_cache: bool = Field(description="True when the text came from the local full-text cache")


class OutlineSection(BaseModel):
    """One section bookmark from the PDF outline, placed in the full text."""

    level: int = Field(description="Nesting depth (1 = top-level section)")
    title: str = Field(description="Section title from the PDF bookmarks")
    page: int = Field(description="1-based page where the section starts")
    char_start: int = Field(
        description="Absolute char offset of the section start in the full read_paper document"
    )
    char_end: int = Field(description="Absolute char offset of the section end (includes subsections)")
    chars: int = Field(description="Characters in the section, including subsections")


class PaperOutline(BaseModel):
    """The paper's section outline (PDF bookmarks) with page numbers and text ranges."""

    paper_id: str
    title: str | None = Field(description="Title when the paper is in the local library")
    page_count: int = Field(description="Number of pages in the PDF")
    has_outline: bool = Field(description="False when the PDF has no bookmarks")
    sections: list[OutlineSection] = Field(description="Sections in document order")


class SearchMatch(BaseModel):
    """One paragraph matching a full-text search inside a paper."""

    page: int = Field(description="1-based page containing the paragraph")
    char_offset: int = Field(
        description="Absolute char offset of the paragraph; pass to read_paper(char_offset=...)"
    )
    snippet: str = Field(description="Short excerpt centered on the query terms")
    score: float = Field(description="Relevance score (idf-weighted term overlap)")


class PaperSearchResults(BaseModel):
    """Best matching paragraphs in one paper."""

    paper_id: str
    title: str | None = Field(description="Title when the paper is in the local library")
    query: str = Field(description="The query that was searched")
    matches: list[SearchMatch] = Field(description="Matches, most relevant first; empty when none")


class KeywordInfo(BaseModel):
    id: int = Field(description="Keyword id")
    query: str = Field(description="Saved arXiv query")
    total_papers: int = Field(description="Stored papers linked to this keyword")
    on_topic_papers: int = Field(description="Stored papers at or above the relevance cutoff")


class KeywordList(BaseModel):
    keywords: list[KeywordInfo]


class AddKeywordResult(BaseModel):
    keyword: KeywordInfo
    created: bool = Field(description="False when the keyword already existed")
    fetch_started: bool = Field(description="True when a background arXiv fetch was started")


class RemoveKeywordResult(BaseModel):
    keyword_id: int
    removed: bool = Field(description="False when no keyword had this id")


class StatusInfo(BaseModel):
    running: bool = Field(description="A fetch or backfill pass is running")
    last_run: float | None = Field(description="Unix timestamp of the last completed fetch")
    last_new: int = Field(description="Papers stored by the last fetch")
    error: str | None = Field(description="Last fetch/backfill error, if any")
    backfill: str | None = Field(description="Current backfill window, if one is running")
    backfill_new: int = Field(description="Papers stored by backfill runs in this process")
    backfill_progress: str = Field(description="Finished/total quarterly backfill windows")
    backfill_since: int = Field(description="Backfill start year; 0 disables backfill")
    min_score: int = Field(description="Relevance cutoff for on-topic papers")
    saved: int = Field(description="Saved papers")
    unread: int = Field(description="Saved papers not marked read")


class FetchResult(BaseModel):
    started: bool = Field(description="True when a background fetch was started")
    message: str
