"""HTTP request and response contracts. Response models are declared on every route."""

from collections.abc import Sequence
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from .models import FetchedPaper, Paper, PaperSeed


class PaperOut(BaseModel):
    id: str
    title: str
    summary: str
    authors: list[str]
    published: str
    categories: list[str]
    score: int
    fetched_at: float | None = None
    keywords: list[str] = Field(default_factory=list)
    vote: int = 0
    saved: bool = False
    read: bool = False
    note: str = ""
    seen: bool = False
    saved_at: float | None = None
    rank: float | None = None
    why: list[str] | None = None

    @classmethod
    def from_paper(
        cls, paper: Paper, *, rank: float | None = None, why: Sequence[str] | None = None
    ) -> "PaperOut":
        return cls(
            id=paper.id,
            title=paper.title,
            summary=paper.summary,
            authors=list(paper.authors),
            published=paper.published,
            categories=list(paper.categories),
            score=paper.score,
            fetched_at=paper.fetched_at,
            keywords=list(paper.keywords),
            vote=paper.vote,
            saved=paper.saved,
            read=paper.read,
            note=paper.note,
            seen=paper.seen,
            saved_at=paper.saved_at,
            rank=rank,
            why=list(why) if why is not None else None,
        )


class ArxivPaperOut(BaseModel):
    """A live (un-stored) arXiv result returned by search and related."""

    id: str
    title: str
    summary: str
    authors: list[str]
    published: str
    updated: str = ""
    categories: list[str]
    score: int

    @classmethod
    def from_fetched(cls, paper: FetchedPaper) -> "ArxivPaperOut":
        entry = paper.entry
        return cls(
            id=entry.id,
            title=entry.title,
            summary=entry.summary,
            authors=list(entry.authors),
            published=entry.published,
            updated=entry.updated,
            categories=list(entry.categories),
            score=paper.score,
        )


class KeywordOut(BaseModel):
    id: int
    query: str
    total: int
    count: int


class KeywordIn(BaseModel):
    query: str = Field(min_length=1, max_length=200)


class KeywordCreatedOut(BaseModel):
    id: int
    query: str


class PaperSeedIn(BaseModel):
    """Paper metadata sent back by the client when acting on a search/related result."""

    model_config = ConfigDict(extra="ignore")

    title: str
    summary: str = ""
    authors: list[str] = Field(default_factory=list)
    published: str = ""
    categories: list[str] = Field(default_factory=list)

    def to_seed(self) -> PaperSeed:
        return PaperSeed(
            title=self.title,
            summary=self.summary,
            authors=tuple(self.authors),
            published=self.published,
            categories=tuple(self.categories),
        )


class VoteIn(BaseModel):
    vote: Literal[-1, 0, 1]
    paper: PaperSeedIn | None = None


class SaveIn(BaseModel):
    saved: bool
    paper: PaperSeedIn | None = None


class SavedPatchIn(BaseModel):
    read: bool | None = None
    note: str | None = Field(default=None, max_length=5000)


class StatusOut(BaseModel):
    running: bool
    last_run: float | None
    last_new: int
    error: str | None
    backfill: str | None
    backfill_new: int
    min_score: int
    backfill_since: int
    backfill_progress: str
    saved: int
    unread: int


class OkOut(BaseModel):
    ok: bool = True


class RefreshOut(BaseModel):
    started: bool
