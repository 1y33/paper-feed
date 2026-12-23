"""Periodic arXiv fetching and the one-time backfill walk through older quarters."""

import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from .arxiv import ArxivSource
from .database import Database
from .models import ArxivEntry, FetchedPaper, SyncStatus
from .policy import Policy
from .settings import Settings
from .thumbs import ThumbnailService

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class BackfillWindow:
    label: str
    start: str
    end: str


def backfill_windows(since: int, now: datetime | None = None) -> list[BackfillWindow]:
    """Quarter-sized submittedDate windows, newest first; the current quarter is left to regular fetches."""
    moment = now or datetime.now(UTC)
    current = (moment.year, (moment.month - 1) // 3)
    windows: list[BackfillWindow] = []
    for year in range(since, moment.year + 1):
        for quarter in range(4):
            if (year, quarter) >= current:
                break
            month = 3 * quarter + 1
            last_day = 31 if month + 2 in (3, 12) else 30
            windows.append(
                BackfillWindow(
                    label=f"{year}-Q{quarter + 1}",
                    start=f"{year}{month:02d}010000",
                    end=f"{year}{month + 2:02d}{last_day}2359",
                )
            )
    windows.reverse()
    return windows


class SyncService:
    """Fetches saved keywords from arXiv, backfills history once per keyword, and reports progress.

    The periodic fetch only sees the newest MAX_PER_KEYWORD papers, so busy keywords never reach
    older work; backfill walks each keyword through quarter windows, records finished windows, and
    therefore resumes after restarts. One keyword failing never stops the others.
    """

    def __init__(
        self,
        *,
        database: Database,
        arxiv: ArxivSource,
        policy: Policy,
        settings: Settings,
        thumbs: ThumbnailService,
        on_papers_changed: Callable[[], None] | None = None,
    ):
        self._database = database
        self._arxiv = arxiv
        self._policy = policy
        self._settings = settings
        self._thumbs = thumbs
        self._on_papers_changed = on_papers_changed or (lambda: None)
        self._status_lock = threading.Lock()
        self._status = SyncStatus()
        self._fetch_lock = threading.Lock()

    @property
    def status(self) -> SyncStatus:
        with self._status_lock:
            return self._status

    def _update(self, **changes: object) -> None:
        with self._status_lock:
            self._status = replace(self._status, **changes)  # type: ignore[arg-type]

    def fetch_all(self, keyword_ids: Sequence[int] | None = None) -> None:
        """Fetch the newest papers for every saved keyword (or only keyword_ids); no-op if already running."""
        if not self._fetch_lock.acquire(blocking=False):
            return
        self._update(running=True, error=None)
        new = 0
        try:
            for keyword in self._database.keywords():
                if keyword_ids and keyword.id not in keyword_ids:
                    continue
                for attempt in range(2):  # one retry for network blips
                    try:
                        entries = self._arxiv.search(
                            self._policy.queries.to_arxiv_query(keyword.query),
                            self._settings.max_per_keyword,
                        )
                        new += self._save(entries, keyword.id)
                        break
                    except Exception as error:  # noqa: BLE001 - one bad keyword must not stop the rest
                        if attempt:
                            self._update(error=f"{keyword.query}: {error}")
                            logger.warning("fetch failed for %s: %s", keyword.query, error)
                        else:
                            time.sleep(self._settings.fetch_retry_delay_seconds)
        finally:
            self._update(running=False, last_run=time.time(), last_new=new)
            self._fetch_lock.release()

    def backfill_keyword(self, keyword_id: int, query: str) -> int:
        """Fetch all unfinished quarter windows for one keyword; returns the number of new papers."""
        if not self._settings.backfill_since:  # backfill disabled
            return 0
        done = self._database.backfill_windows_done(keyword_id)
        new = 0
        for window in backfill_windows(self._settings.backfill_since):
            if window.label in done:
                continue
            self._update(backfill=f"{query} {window.label}")
            search_query = (
                f"({self._policy.queries.to_arxiv_query(query)})"
                f" AND submittedDate:[{window.start} TO {window.end}]"
            )
            total, start = 0, 0
            while True:
                entries = self._arxiv.search(search_query, self._settings.backfill_page, start=start)
                if not entries and start == 0:  # arXiv sometimes returns an empty page; retry once
                    time.sleep(self._settings.fetch_retry_delay_seconds)
                    entries = self._arxiv.search(search_query, self._settings.backfill_page, start=start)
                new += self._save(entries, keyword_id)
                total += len(entries)
                if len(entries) < self._settings.backfill_page:
                    break
                start += self._settings.backfill_page
            self._database.mark_backfill_window_done(keyword_id, window.label, total)
        return new

    def backfill_all(self) -> None:
        """Walk every keyword through its unfinished windows; failures retry on the next pass."""
        if not self._settings.backfill_since:
            return
        for keyword in self._database.keywords():
            try:
                self._update(
                    backfill_new=self.status.backfill_new + self.backfill_keyword(keyword.id, keyword.query)
                )
            except Exception as error:  # noqa: BLE001 - unfinished windows are retried next pass
                self._update(error=f"backfill {keyword.query}: {error}")
                logger.warning("backfill failed for %s: %s", keyword.query, error)
        self._update(backfill=None)

    def run_forever(self, stop: threading.Event, *, warm_feed: Callable[[], None]) -> None:
        """Scheduler loop: fetch, rebuild ranking while nobody is waiting, backfill, repeat."""
        while not stop.is_set():
            self.fetch_all()
            warm_feed()
            self.backfill_all()
            warm_feed()
            stop.wait(self._settings.fetch_interval_hours * 3600)

    def _save(self, entries: Sequence[ArxivEntry], keyword_id: int) -> int:
        papers = [
            FetchedPaper(
                entry=entry,
                score=self._policy.relevance.score(entry.title, entry.summary, entry.categories),
            )
            for entry in entries
        ]
        new_count, inserted = self._database.save_papers(papers, keyword_id)
        if new_count:
            self._on_papers_changed()
        self._thumbs.ensure_many(paper.entry.id for paper in inserted if paper.score >= self._settings.min_score)
        return new_count
