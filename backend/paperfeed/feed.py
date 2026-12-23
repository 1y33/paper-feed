"""Cached ranked feed shared by request handlers, the warmer and the MCP tools."""

import logging
import threading
import time

from .database import Database
from .models import Rankable, RankedPaper, RankInputs
from .ranking import Ranker

logger = logging.getLogger(__name__)


class FeedCache:
    """Ranked feed, rebuilt only when paper content, interactions or the hour change.

    Paper content is snapshotted separately from interactions: voting, saving or opening a paper
    only re-reads the small interaction tables and re-ranks, never the whole paper table.
    """

    def __init__(self, *, database: Database, ranker: Ranker, min_score: int):
        self._database = database
        self._ranker = ranker
        self._min_score = min_score
        self._lock = threading.Lock()
        self._content_version = 0
        self._rank_version = 0
        self._snapshot: RankInputs | None = None
        self._snapshot_version: int | None = None
        self._key: tuple[int, int, int] | None = None
        self._papers: list[RankedPaper[Rankable]] = []

    def papers_changed(self) -> None:
        """Call when papers are inserted, removed or re-scored."""
        with self._lock:
            self._content_version += 1
            self._rank_version += 1

    def interactions_changed(self) -> None:
        """Call when votes, saves, notes or opens change."""
        with self._lock:
            self._rank_version += 1

    def get(self, *, limit: int, offset: int) -> list[RankedPaper[Rankable]]:
        with self._lock:
            key = (self._content_version, self._rank_version, int(time.time() // 3600))
            if self._key != key:  # single flight: concurrent callers wait for one rebuild
                if self._snapshot is None or self._snapshot_version != self._content_version:
                    self._snapshot = self._database.rank_candidates(self._min_score)
                    self._snapshot_version = self._content_version
                self._papers = self._recompute(self._snapshot)
                self._key = key
            return self._papers[offset : offset + limit]

    def warm(self) -> None:
        """Precompute off the request path (startup and after scheduled fetches)."""
        try:
            self.get(limit=1, offset=0)
        except Exception:  # noqa: BLE001 - never let a warm-up failure take down the caller
            logger.warning("feed warm-up failed", exc_info=True)

    def _recompute(self, snapshot: RankInputs) -> list[RankedPaper[Rankable]]:
        interactions = self._database.interactions()
        # Downvoted papers stay out of the feed but still shape the taste profile.
        papers = [*snapshot.candidates, *snapshot.downvoted]
        ranked = self._ranker.rank(
            papers,
            votes=interactions.votes,
            saved=interactions.saved,
            seen=interactions.seen,
            vectors=self._ranker.cached_vectors(papers),
        )
        return [item for item in ranked if interactions.votes.get(item.paper.id, 0) != -1]
