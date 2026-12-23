"""Internal records passed between storage, ranking, syncing and the HTTP layer."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Paper:
    """A stored paper together with the user's interaction state."""

    id: str
    title: str
    summary: str
    authors: tuple[str, ...]
    published: str
    categories: tuple[str, ...]
    score: int
    fetched_at: float | None = None
    keywords: tuple[str, ...] = ()
    vote: int = 0
    saved: bool = False
    read: bool = False
    note: str = ""
    seen: bool = False
    saved_at: float | None = None


@dataclass(frozen=True, slots=True)
class Candidate:
    """Paper content that ranking needs; interaction state is overlaid when a page is served."""

    id: str
    title: str
    summary: str
    published: str
    score: int
    keywords: tuple[str, ...] = ()


Rankable = Candidate | Paper


@dataclass(frozen=True, slots=True)
class ArxivEntry:
    """One arXiv result as parsed from the API, before scoring."""

    id: str
    title: str
    summary: str
    authors: tuple[str, ...]
    published: str
    updated: str
    categories: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class FetchedPaper:
    """An arXiv entry with its computed domain relevance score."""

    entry: ArxivEntry
    score: int


@dataclass(frozen=True, slots=True)
class PaperSeed:
    """Client-supplied metadata for a paper that is not stored yet."""

    title: str
    summary: str = ""
    authors: tuple[str, ...] = ()
    published: str = ""
    categories: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Keyword:
    id: int
    query: str


@dataclass(frozen=True, slots=True)
class KeywordStats:
    id: int
    query: str
    total: int
    count: int


@dataclass(frozen=True, slots=True)
class RankedPaper[T]:
    paper: T
    rank: float
    why: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RankInputs:
    """Paper content ranking may consider; independent of votes/saves/opens."""

    candidates: tuple[Candidate, ...]
    downvoted: tuple[Candidate, ...]


@dataclass(frozen=True, slots=True)
class Interactions:
    """Current user state that shapes ranking, read fresh on every rebuild."""

    votes: dict[str, int]
    saved: frozenset[str]
    seen: frozenset[str]


@dataclass(frozen=True, slots=True)
class StatusCounts:
    backfill_windows: int
    keywords: int
    saved: int
    unread: int


@dataclass(frozen=True, slots=True)
class SyncStatus:
    running: bool = False
    last_run: float | None = None
    last_new: int = 0
    error: str | None = None
    backfill: str | None = None
    backfill_new: int = 0
