"""Service assembly: the object graph shared by the HTTP app, background jobs and MCP tools."""

from dataclasses import dataclass

from .arxiv import ArxivClient, ArxivSource
from .database import Database
from .feed import FeedCache
from .fulltext import FilesystemPdfStore, FilesystemTextStore, FullTextService, PdfStore, TextStore
from .library import Library
from .policy import Policy, load_policy
from .ranking import Ranker
from .settings import Settings
from .sync import SyncService
from .thumbs import (
    FilesystemThumbnailStore,
    ThumbnailRenderer,
    ThumbnailService,
    ThumbnailStore,
)


@dataclass(frozen=True, slots=True)
class Services:
    """Long-lived collaborators, assembled once per application instance."""

    settings: Settings
    policy: Policy
    database: Database
    ranker: Ranker
    feed: FeedCache
    thumb_store: ThumbnailStore
    thumbs: ThumbnailService
    text_store: TextStore
    pdf_store: PdfStore
    texts: FullTextService
    sync: SyncService
    library: Library


def build_services(settings: Settings, *, arxiv: ArxivSource | None = None) -> Services:
    """Assemble the object graph. No I/O happens here; the lifespan opens the database and threads."""
    policy = load_policy(settings.policy_file, half_life_days=settings.half_life_days)
    database = Database(settings.db_path)
    arxiv_source = arxiv or ArxivClient(min_interval_seconds=settings.arxiv_min_interval_seconds)
    ranker = Ranker(policy.ranking)
    feed = FeedCache(database=database, ranker=ranker, min_score=settings.min_score)
    thumb_store = FilesystemThumbnailStore(settings.thumbs_dir)
    thumbs = ThumbnailService(
        store=thumb_store,
        renderer=ThumbnailRenderer(dpi=settings.thumb_dpi, quality=settings.thumb_quality),
        fetch_pdf=arxiv_source.fetch_pdf,
        workers=settings.thumb_workers,
    )
    text_store = FilesystemTextStore(settings.text_dir)
    pdf_store = FilesystemPdfStore(settings.pdf_dir)
    texts = FullTextService(store=text_store, pdf_store=pdf_store, arxiv=arxiv_source)
    sync = SyncService(
        database=database,
        arxiv=arxiv_source,
        policy=policy,
        settings=settings,
        thumbs=thumbs,
        on_papers_changed=feed.papers_changed,
    )
    library = Library(
        database=database,
        arxiv=arxiv_source,
        policy=policy,
        feed=feed,
        thumbs=thumb_store,
        text_store=text_store,
        pdf_store=pdf_store,
        min_score=settings.min_score,
    )
    return Services(
        settings=settings,
        policy=policy,
        database=database,
        ranker=ranker,
        feed=feed,
        thumb_store=thumb_store,
        thumbs=thumbs,
        text_store=text_store,
        pdf_store=pdf_store,
        texts=texts,
        sync=sync,
        library=library,
    )
