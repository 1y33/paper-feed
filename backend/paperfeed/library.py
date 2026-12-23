"""Use cases over the stored library: keywords, papers, feed, saved list, votes, search, related."""

import re

from .arxiv import ArxivSource, check_arxiv_id
from .database import Database
from .errors import UpstreamError
from .feed import FeedCache
from .fulltext import PdfStore, TextStore
from .models import ArxivEntry, FetchedPaper, KeywordStats, Paper, PaperSeed, RankedPaper
from .policy import Policy
from .thumbs import ThumbnailStore

_TITLE_WORD = re.compile(r"[A-Za-z][A-Za-z0-9\-]{3,}")


class Library:
    """Library operations as the UI sees them; HTTP and background jobs both call this."""

    def __init__(
        self,
        *,
        database: Database,
        arxiv: ArxivSource,
        policy: Policy,
        feed: FeedCache,
        thumbs: ThumbnailStore,
        text_store: TextStore,
        pdf_store: PdfStore,
        min_score: int,
    ):
        self._database = database
        self._arxiv = arxiv
        self._policy = policy
        self._feed = feed
        self._thumbs = thumbs
        self._text_store = text_store
        self._pdf_store = pdf_store
        self._min_score = min_score

    # ---------- keywords ----------

    def keyword_stats(self) -> list[KeywordStats]:
        return self._database.keyword_stats(self._min_score)

    def add_keyword(self, query: str) -> int:
        return self._database.add_keyword(query.strip())

    def delete_keyword(self, keyword_id: int) -> None:
        removed = self._database.delete_keyword(keyword_id)
        for paper_id in removed:
            self._thumbs.delete(paper_id)
            self._text_store.delete(paper_id)
            self._pdf_store.delete(paper_id)
        self._feed.papers_changed()

    # ---------- papers ----------

    def papers(
        self,
        *,
        keyword_id: int | None,
        query: str,
        limit: int,
        offset: int,
        include_off_topic: bool,
    ) -> list[Paper]:
        return self._database.list_papers(
            keyword_id=keyword_id,
            query=query,
            limit=limit,
            offset=offset,
            include_off_topic=include_off_topic,
            min_score=self._min_score,
        )

    def feed(self, *, limit: int, offset: int) -> list[RankedPaper[Paper]]:
        ranked = self._feed.get(limit=limit, offset=offset)
        if not ranked:
            return []
        fresh = {paper.id: paper for paper in self._database.papers_by_ids([item.paper.id for item in ranked])}
        return [
            RankedPaper(paper=fresh[item.paper.id], rank=item.rank, why=item.why)
            for item in ranked
            if item.paper.id in fresh
        ]

    # ---------- interactions ----------

    def vote(self, paper_id: str, vote: int, seed: PaperSeed | None) -> None:
        check_arxiv_id(paper_id)
        self._ensure_paper(paper_id, seed)
        self._database.set_vote(paper_id, vote)
        self._feed.interactions_changed()

    def save(self, paper_id: str, *, saved: bool, seed: PaperSeed | None) -> None:
        check_arxiv_id(paper_id)
        self._ensure_paper(paper_id, seed)
        self._database.set_saved(paper_id, saved=saved)
        self._feed.interactions_changed()

    def mark_seen(self, paper_id: str) -> None:
        check_arxiv_id(paper_id)
        if self._database.mark_seen(paper_id):
            self._feed.interactions_changed()

    def saved(self, *, read: bool | None) -> list[Paper]:
        return self._database.saved_papers(read=read)

    def update_saved(self, paper_id: str, *, read: bool | None, note: str | None) -> None:
        check_arxiv_id(paper_id)
        self._database.update_saved(paper_id, read=read, note=note)
        self._feed.interactions_changed()

    # ---------- single papers ----------

    def lookup_paper(self, paper_id: str) -> Paper | None:
        """Stored paper, or transient metadata fetched from arXiv without storing it."""
        check_arxiv_id(paper_id)
        stored = self._database.papers_by_ids([paper_id])
        if stored:
            return stored[0]
        entry = self._arxiv.fetch_entry(paper_id)
        return None if entry is None else self._transient_paper(entry)

    def ensure_paper(self, paper_id: str) -> Paper:
        """Return the stored paper, importing its metadata from arXiv if it is not in the library."""
        check_arxiv_id(paper_id)
        stored = self._database.papers_by_ids([paper_id])
        if stored:
            return stored[0]
        entry = self._arxiv.fetch_entry(paper_id)
        if entry is None:
            raise UpstreamError(f"paper {paper_id} was not found on arXiv")
        score = self._policy.relevance.score(entry.title, entry.summary, entry.categories)
        seed = PaperSeed(
            title=entry.title,
            summary=entry.summary,
            authors=entry.authors,
            published=entry.published,
            categories=entry.categories,
        )
        self._database.insert_paper(paper_id, seed, score)
        self._feed.papers_changed()
        stored = self._database.papers_by_ids([paper_id])
        return stored[0] if stored else self._transient_paper(entry)

    def _transient_paper(self, entry: ArxivEntry) -> Paper:
        return Paper(
            id=entry.id,
            title=entry.title,
            summary=entry.summary,
            authors=entry.authors,
            published=entry.published,
            categories=entry.categories,
            score=self._policy.relevance.score(entry.title, entry.summary, entry.categories),
        )

    # ---------- live arXiv ----------

    def search(self, query: str, *, limit: int = 50, start: int = 0) -> list[FetchedPaper]:
        """Live arXiv search, not stored. Empty query returns no results."""
        text = query.strip()
        if not text:
            return []
        try:
            entries = self._arxiv.search(self._policy.queries.to_arxiv_query(text), limit, start=start)
        except Exception as error:
            raise UpstreamError(f"arXiv error: {error}") from error
        return [self._scored(entry) for entry in entries]

    def related(self, paper_id: str, title: str) -> list[FetchedPaper]:
        """Semantic Scholar recommendations; falls back to an arXiv title-word search."""
        check_arxiv_id(paper_id)
        try:
            recommendations = self._arxiv.recommendations(paper_id)
        except Exception:  # noqa: BLE001 - any Semantic Scholar failure falls back to arXiv
            recommendations = []
        if recommendations:
            return [self._scored(entry) for entry in recommendations]
        words = [
            word for word in _TITLE_WORD.findall(title) if word.lower() not in self._policy.related.stopwords
        ][:6]
        if not words:
            return []
        entries = self._arxiv.search(" OR ".join(f"ti:{word}" for word in words), 30, sort="relevance")
        return [self._scored(entry) for entry in entries if entry.id != paper_id]

    def _scored(self, entry: ArxivEntry) -> FetchedPaper:
        return FetchedPaper(
            entry=entry,
            score=self._policy.relevance.score(entry.title, entry.summary, entry.categories),
        )

    def _ensure_paper(self, paper_id: str, seed: PaperSeed | None) -> None:
        """Store a search/related result the user acted on, so votes and saves have a row to join."""
        if seed is None or self._database.paper_exists(paper_id):
            return
        score = self._policy.relevance.score(seed.title, seed.summary, seed.categories)
        self._database.insert_paper(paper_id, seed, score)
        self._feed.papers_changed()


def _bib_escape(text: str) -> str:
    return re.sub(r"([&%$#_])", r"\\\1", text)


def bibtex(paper: Paper) -> str:
    """One @misc entry with arXiv metadata, keyed <lastname><year><titleword>."""
    year = paper.published[:4] or "n.d."
    first_author = (paper.authors or ("anon",))[0]
    last_name = first_author.split()[-1] if first_author.split() else ""
    last = re.sub(r"[^A-Za-z]", "", last_name).lower() or "anon"
    word = next((word.lower() for word in re.findall(r"[A-Za-z]{4,}", paper.title)), "paper")
    fields = {
        "title": "{" + _bib_escape(paper.title) + "}",
        "author": " and ".join(_bib_escape(author) for author in paper.authors),
        "year": year,
        "eprint": paper.id,
        "archivePrefix": "arXiv",
        "primaryClass": (paper.categories or ("",))[0],
        "url": f"https://arxiv.org/abs/{paper.id}",
    }
    body = ",\n".join(f"  {name} = {{{value}}}" for name, value in fields.items() if value)
    return f"@misc{{{last}{year}{word},\n{body}\n}}\n"
