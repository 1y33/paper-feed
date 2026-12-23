"""FastAPI application: HTTP contracts, middleware, lifecycle and MCP mounting."""

import gzip
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from mcp.server.fastmcp import FastMCP
from starlette.datastructures import Headers, MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .arxiv import check_arxiv_id
from .errors import InvalidArxivId, UpstreamError
from .library import bibtex
from .mcp_server import create_mcp
from .schemas import (
    ArxivPaperOut,
    KeywordCreatedOut,
    KeywordIn,
    KeywordOut,
    OkOut,
    PaperOut,
    RefreshOut,
    SavedPatchIn,
    SaveIn,
    StatusOut,
    VoteIn,
)
from .services import Services, build_services
from .settings import Settings, load_settings
from .sync import backfill_windows

logger = logging.getLogger(__name__)

_COMPRESSIBLE_TYPES = (
    "text/",
    "application/json",
    "application/javascript",
    "application/x-bibtex",
    "image/svg+xml",
)
_MAX_PAGE = 200


class CachedStaticFiles(StaticFiles):
    """Hashed build assets are immutable; index.html must revalidate so new builds are picked up."""

    async def get_response(self, path: str, scope: Scope) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            if path.startswith("assets/"):
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            else:
                # index.html, icons, manifest: revalidate so new builds show up on reload
                response.headers["Cache-Control"] = "no-cache"
        return response


class GzipTextMiddleware:
    """Gzip text/JSON responses above 1KB. Images, fonts, PDFs and SSE streams pass untouched."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or "gzip" not in Headers(scope=scope).get("accept-encoding", ""):
            await self.app(scope, receive, send)
            return
        start: Message | None = None
        compress = False
        body = bytearray()

        async def capture(message: Message) -> None:
            nonlocal start, compress, body
            if message["type"] == "http.response.start":
                headers = Headers(raw=message["headers"])
                content_type = headers.get("content-type", "")
                compress = (
                    content_type.startswith(_COMPRESSIBLE_TYPES)
                    and not content_type.startswith("text/event-stream")
                    and "content-encoding" not in headers
                )
                if compress:
                    start = message
                else:
                    await send(message)
                return
            if not compress or start is None:
                await send(message)
                return
            body.extend(message.get("body", b""))
            if message.get("more_body"):
                return
            headers = MutableHeaders(raw=start["headers"])
            payload = bytes(body)
            if len(payload) >= 1024:
                payload = gzip.compress(payload, compresslevel=6)
                headers["content-encoding"] = "gzip"
                headers["content-length"] = str(len(payload))
                headers.add_vary_header("accept-encoding")
            await send(start)
            await send({"type": "http.response.body", "body": payload, "more_body": False})

        await self.app(scope, receive, capture)


def _warm_thumbs(services: Services) -> None:
    """Convert legacy PNG previews and pre-render the newest on-topic papers."""
    try:
        services.thumbs.upgrade(quality=services.settings.thumb_quality)
        if services.settings.thumb_prefetch > 0:
            ids = services.database.prefetch_paper_ids(
                services.settings.min_score, services.settings.thumb_prefetch
            )
            services.thumbs.ensure_many(ids)
    except Exception:  # noqa: BLE001 - warm-up must never take the server down
        logger.warning("thumbnail warm-up failed", exc_info=True)


def _lifespan(
    services: Services, *, background: bool, mcp: FastMCP
) -> Callable[[FastAPI], AbstractAsyncContextManager[None]]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        services.database.initialize(
            relevance=services.policy.relevance,
            default_keywords=services.policy.queries.default_keywords,
        )
        stop = threading.Event()
        if background:
            threads = [
                threading.Thread(
                    target=services.sync.run_forever,
                    args=(stop,),
                    kwargs={"warm_feed": services.feed.warm},
                    name="arxiv-sync",
                    daemon=True,
                ),
                threading.Thread(target=services.feed.warm, name="feed-warm", daemon=True),
                threading.Thread(target=_warm_thumbs, args=(services,), name="thumb-warm", daemon=True),
            ]
            for thread in threads:
                thread.start()
        try:
            # The MCP streamable-HTTP session manager owns a task group that must be running
            # while requests are served; when mounted in FastAPI we run it in our own lifespan.
            async with mcp.session_manager.run():
                yield
        finally:
            stop.set()
            services.thumbs.shutdown()

    return lifespan


def _validation_detail(error: RequestValidationError) -> str:
    parts = []
    for item in error.errors():
        location = ".".join(str(part) for part in item["loc"] if part not in ("body", "query", "path"))
        message = item["msg"]
        parts.append(f"{location}: {message}" if location else message)
    return "; ".join(parts) or "invalid request"


def _page_bounds(limit: int, offset: int) -> tuple[int, int]:
    return min(max(limit, 0), _MAX_PAGE), max(offset, 0)


def _register_keyword_routes(app: FastAPI, services: Services) -> None:
    library = services.library

    # ---------- keywords ----------

    @app.get("/api/keywords", response_model=list[KeywordOut])
    def list_keywords() -> list[KeywordOut]:
        return [
            KeywordOut(id=item.id, query=item.query, total=item.total, count=item.count)
            for item in library.keyword_stats()
        ]

    @app.post("/api/keywords", response_model=KeywordCreatedOut)
    def add_keyword(body: KeywordIn, background: BackgroundTasks) -> KeywordCreatedOut:
        query = body.query.strip()
        if not query:
            raise HTTPException(400, "query must be 1-200 chars")
        keyword_id = library.add_keyword(query)
        background.add_task(services.sync.fetch_all, [keyword_id])
        background.add_task(services.sync.backfill_keyword, keyword_id, query)
        return KeywordCreatedOut(id=keyword_id, query=query)

    @app.delete("/api/keywords/{keyword_id}", response_model=OkOut)
    def delete_keyword(keyword_id: int) -> OkOut:
        library.delete_keyword(keyword_id)
        return OkOut()


def _register_paper_routes(app: FastAPI, services: Services) -> None:
    library = services.library

    # ---------- papers + feed ----------

    @app.get("/api/papers", response_model=list[PaperOut])
    def list_papers(
        keyword_id: int | None = None,
        q: str = "",
        limit: int = 60,
        offset: int = 0,
        all: bool = False,  # noqa: FBT001, FBT002 - HTTP query parameter name is part of the API
    ) -> list[PaperOut]:
        bounded_limit, bounded_offset = _page_bounds(limit, offset)
        papers = library.papers(
            keyword_id=keyword_id,
            query=q,
            limit=bounded_limit,
            offset=bounded_offset,
            include_off_topic=all,
        )
        return [PaperOut.from_paper(paper) for paper in papers]

    @app.get("/api/feed", response_model=list[PaperOut])
    def feed(limit: int = 60, offset: int = 0) -> list[PaperOut]:
        bounded_limit, bounded_offset = _page_bounds(limit, offset)
        ranked = library.feed(limit=bounded_limit, offset=bounded_offset)
        return [PaperOut.from_paper(item.paper, rank=item.rank, why=item.why) for item in ranked]

    # ---------- interactions on one paper ----------

    @app.post("/api/papers/{paper_id:path}/vote", response_model=OkOut)
    def vote(paper_id: str, body: VoteIn) -> OkOut:
        library.vote(paper_id, body.vote, body.paper.to_seed() if body.paper else None)
        return OkOut()

    @app.post("/api/papers/{paper_id:path}/save", response_model=OkOut)
    def save(paper_id: str, body: SaveIn) -> OkOut:
        library.save(paper_id, saved=body.saved, seed=body.paper.to_seed() if body.paper else None)
        return OkOut()

    @app.post("/api/papers/{paper_id:path}/seen", response_model=OkOut)
    def mark_seen(paper_id: str) -> OkOut:
        library.mark_seen(paper_id)
        return OkOut()

    @app.get("/api/papers/{paper_id:path}/thumb")
    def thumb(paper_id: str) -> Response:
        check_arxiv_id(paper_id)
        found = services.thumbs.read(paper_id)
        if found is None:
            services.thumbs.ensure(paper_id)
            raise HTTPException(404, "thumbnail not ready", headers={"Retry-After": "2"})
        data, media_type = found
        return Response(
            content=data,
            media_type=media_type,
            headers={"Cache-Control": "public, max-age=31536000, immutable"},
        )

    @app.get("/api/papers/{paper_id:path}/related", response_model=list[ArxivPaperOut])
    def related(paper_id: str, title: str = "") -> list[ArxivPaperOut]:
        return [ArxivPaperOut.from_fetched(paper) for paper in library.related(paper_id, title)]


def _register_saved_routes(app: FastAPI, services: Services) -> None:
    library = services.library

    # ---------- saved list ----------

    @app.get("/api/saved", response_model=list[PaperOut])
    def list_saved(read: bool | None = None) -> list[PaperOut]:  # noqa: FBT001, FBT002 - query parameter
        return [PaperOut.from_paper(paper) for paper in library.saved(read=read)]

    @app.get("/api/saved/export.bib")
    def export_saved() -> Response:
        entries = "\n".join(bibtex(paper) for paper in library.saved(read=None))
        return Response(
            entries,
            media_type="application/x-bibtex",
            headers={"Content-Disposition": 'attachment; filename="saved-papers.bib"'},
        )

    @app.patch("/api/saved/{paper_id:path}", response_model=OkOut)
    def update_saved(paper_id: str, body: SavedPatchIn) -> OkOut:
        library.update_saved(paper_id, read=body.read, note=body.note)
        return OkOut()


def _register_sync_routes(app: FastAPI, services: Services) -> None:
    settings = services.settings
    library = services.library

    # ---------- live arXiv ----------

    @app.get("/api/search", response_model=list[ArxivPaperOut])
    def search(q: str) -> list[ArxivPaperOut]:
        return [ArxivPaperOut.from_fetched(paper) for paper in library.search(q)]

    # ---------- sync status ----------

    @app.post("/api/refresh", response_model=RefreshOut)
    def refresh(background: BackgroundTasks) -> RefreshOut:
        started = not services.sync.status.running
        background.add_task(services.sync.fetch_all)
        return RefreshOut(started=started)

    @app.get("/api/status", response_model=StatusOut)
    def get_status() -> StatusOut:
        status = services.sync.status
        counts = services.database.status_counts()
        total = counts.keywords * len(backfill_windows(settings.backfill_since)) if settings.backfill_since else 0
        return StatusOut(
            running=status.running,
            last_run=status.last_run,
            last_new=status.last_new,
            error=status.error,
            backfill=status.backfill,
            backfill_new=status.backfill_new,
            min_score=settings.min_score,
            backfill_since=settings.backfill_since,
            backfill_progress=f"{counts.backfill_windows}/{total} windows",
            saved=counts.saved,
            unread=counts.unread,
        )

    # ---------- health ----------

    @app.get("/api/health", response_model=OkOut)
    def health() -> OkOut:
        return OkOut()


def create_app(
    settings: Settings | None = None,
    *,
    background: bool = True,
    services: Services | None = None,
) -> FastAPI:
    """Build the application. background=False keeps tests free of scheduler and network threads."""
    resolved = settings or load_settings()
    wired = services or build_services(resolved)
    mcp = create_mcp(wired)
    mcp_app = mcp.streamable_http_app()
    # Register the streamable-HTTP endpoint directly on the main router: mounting the sub-app at
    # /mcp would redirect /mcp to /mcp/ and POST redirects are awkward for MCP clients.
    mcp_route = next(route for route in mcp_app.routes if getattr(route, "path", None) == "/mcp")
    app = FastAPI(title="paper-feed", lifespan=_lifespan(wired, background=background, mcp=mcp))
    app.state.services = wired
    app.add_middleware(GzipTextMiddleware)

    @app.exception_handler(InvalidArxivId)
    async def invalid_arxiv_id(request: Request, error: InvalidArxivId) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=400)

    @app.exception_handler(UpstreamError)
    async def upstream_failure(request: Request, error: UpstreamError) -> JSONResponse:
        return JSONResponse({"detail": str(error)}, status_code=502)

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, error: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": _validation_detail(error)}, status_code=400)

    _register_keyword_routes(app, wired)
    _register_paper_routes(app, wired)
    _register_saved_routes(app, wired)
    _register_sync_routes(app, wired)
    app.router.routes.append(mcp_route)
    if wired.settings.static_dir.exists():
        app.mount("/", CachedStaticFiles(directory=wired.settings.static_dir, html=True), name="static")
    return app
