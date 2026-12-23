"""Agent-facing MCP server: keywords, feed, paper metadata, full-PDF reading and notes.

Mounted into the FastAPI app at /mcp (streamable HTTP, stateless) and also runnable over stdio via
python -m paperfeed.mcp_stdio. Every tool returns a Pydantic model, so clients get output schemas
as well as input schemas. Tool bodies that touch SQLite or the network are plain functions run
through asyncio.to_thread so they never block the shared event loop.
"""

import asyncio
import logging
import threading
from typing import Annotated, Any, Literal

from mcp.server.fastmcp import FastMCP, Image
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field

from .arxiv import check_arxiv_id
from .fulltext import find_section, page_range_for_span, search_document, section_spans
from .mcp_models import (
    AddKeywordResult,
    FetchResult,
    KeywordInfo,
    KeywordList,
    OutlineSection,
    PaperDetail,
    PaperList,
    PaperOutline,
    PaperSearchResults,
    PaperSummary,
    PaperTextChunk,
    RemoveKeywordResult,
    SearchMatch,
    StatusInfo,
)
from .models import KeywordStats, Paper
from .services import Services
from .sync import backfill_windows

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "Personal arXiv reading assistant. Efficient reading flow: list_keywords then list_papers or "
    "get_feed for discovery (abstracts off by default); get_paper for metadata and abstract; "
    "get_paper_outline for section page and character ranges; read_paper only what you need "
    "(section=... for a named section, or page_start/page_end, or char_offset=...), following "
    "next_char_offset while truncated; search_paper to jump straight to paragraphs about a topic "
    "or result with page numbers and char offsets. Use get_page_image only for pages whose visual "
    "content matters (figures, tables, equations, scanned pages). update_paper saves papers and "
    "records notes/votes/read state; add_keyword tracks a new topic; get_status shows fetch "
    "progress. Paper ids are arXiv ids such as 2401.12345. Prefer section/search/targeted reads "
    "over loading whole papers into context."
)

_READ_ONLY = ToolAnnotations(readOnlyHint=True)
_READ_ONLY_WEB = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
_WRITE = ToolAnnotations(readOnlyHint=False, idempotentHint=True)
_WRITE_WEB = ToolAnnotations(readOnlyHint=False, idempotentHint=True, openWorldHint=True)

_ALLOWED_HOSTS = [
    "127.0.0.1:*",
    "localhost:*",
    "[::1]:*",
    "paper-feed:*",
    "127.0.0.1",
    "localhost",
    "paper-feed",
]


def _keyword_info(stats: KeywordStats) -> KeywordInfo:
    return KeywordInfo(id=stats.id, query=stats.query, total_papers=stats.total, on_topic_papers=stats.count)


def _keyword_infos(services: Services) -> list[KeywordInfo]:
    return [_keyword_info(stats) for stats in services.library.keyword_stats()]


def _page(summaries: list[PaperSummary], *, offset: int, limit: int) -> PaperList:
    """Build a page from a limit+1 probe: the extra row only signals has_more."""
    has_more = len(summaries) > limit
    papers = summaries[:limit]
    return PaperList(
        papers=papers,
        count=len(papers),
        offset=offset,
        limit=limit,
        has_more=has_more,
        next_offset=offset + len(papers) if has_more else None,
    )


def _paper_detail(services: Services, paper: Paper, *, in_library: bool) -> PaperDetail:
    return PaperDetail.from_paper(
        paper, in_library=in_library, full_text_cached=services.texts.is_cached(paper.id)
    )


def _fetch_keyword_in_background(services: Services, keyword_id: int, query: str) -> None:
    def run() -> None:
        try:
            services.sync.fetch_all([keyword_id])
            if services.settings.backfill_since:
                services.sync.backfill_keyword(keyword_id, query)
            services.feed.warm()
        except Exception:  # noqa: BLE001 - background task: log and stop
            logger.warning("background fetch failed for keyword %s", query, exc_info=True)

    threading.Thread(target=run, name=f"keyword-fetch-{keyword_id}", daemon=True).start()


def create_mcp(services: Services) -> FastMCP:
    """Build the MCP server bound to one service graph."""
    library = services.library
    settings = services.settings

    mcp = FastMCP(
        name="paper-feed",
        instructions=_INSTRUCTIONS,
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        log_level="WARNING",
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=_ALLOWED_HOSTS,
        ),
    )

    # ---------- keywords ----------

    @mcp.tool(
        name="list_keywords",
        description=(
            "List saved arXiv keywords with how many stored papers each found (total_papers) and "
            "how many pass the domain relevance filter (on_topic_papers)."
        ),
        annotations=_READ_ONLY,
    )
    async def list_keywords() -> KeywordList:
        return KeywordList(keywords=await asyncio.to_thread(_keyword_infos, services))

    @mcp.tool(
        name="add_keyword",
        description=(
            "Add an arXiv keyword to the feed and start fetching matching papers in the background. "
            "Query syntax: plain words are ANDed and matched in title/abstract with synonym "
            'expansion (cuda moe); quoted text is a phrase ("mega kernel" gpu); raw arXiv syntax '
            "passes through unchanged (ti:triton AND cat:cs.DC). Returns immediately; poll "
            "get_status or call list_papers(keyword=...) after a fetch completes."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True, openWorldHint=True),
    )
    async def add_keyword(
        query: Annotated[
            str,
            Field(description="arXiv keyword or query, 1-200 characters", min_length=1, max_length=200),
        ],
    ) -> AddKeywordResult:
        def work() -> AddKeywordResult:
            text = query.strip()
            if not text:
                raise ValueError("query must not be blank")
            existing = next((item for item in library.keyword_stats() if item.query == text), None)
            if existing is not None:
                return AddKeywordResult(keyword=_keyword_info(existing), created=False, fetch_started=False)
            keyword_id = library.add_keyword(text)
            _fetch_keyword_in_background(services, keyword_id, text)
            created = next(item for item in library.keyword_stats() if item.id == keyword_id)
            return AddKeywordResult(keyword=_keyword_info(created), created=True, fetch_started=True)

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="remove_keyword",
        description=(
            "Remove a saved keyword by id. Papers that no other keyword, vote or save references "
            "are deleted from the library, including their cached preview and full text."
        ),
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=True),
    )
    async def remove_keyword(
        keyword_id: Annotated[int, Field(description="Keyword id from list_keywords")],
    ) -> RemoveKeywordResult:
        def work() -> RemoveKeywordResult:
            exists = any(item.id == keyword_id for item in library.keyword_stats())
            if exists:
                library.delete_keyword(keyword_id)
            return RemoveKeywordResult(keyword_id=keyword_id, removed=exists)

        return await asyncio.to_thread(work)

    # ---------- discovery ----------

    @mcp.tool(
        name="list_papers",
        description=(
            "Newest papers from the local library, optionally filtered by a saved keyword or a "
            "title/abstract substring. Off-topic papers (relevance score below the cutoff) are "
            "hidden unless include_off_topic=true. Abstracts are omitted by default to keep the "
            "response small; set include_abstract=true or call get_paper for a specific paper."
        ),
        annotations=_READ_ONLY,
    )
    async def list_papers(
        keyword: Annotated[
            str | None,
            Field(description="Only papers found by this saved keyword query (exact, case-insensitive)"),
        ] = None,
        keyword_id: Annotated[
            int | None, Field(description="Only papers found by this keyword id from list_keywords")
        ] = None,
        search: Annotated[
            str | None, Field(description="Case-insensitive substring matched against title and abstract")
        ] = None,
        include_off_topic: Annotated[
            bool, Field(description="Include papers below the domain relevance cutoff")
        ] = False,
        include_abstract: Annotated[
            bool, Field(description="Include each paper's abstract (about 1.5 KB per paper)")
        ] = False,
        limit: Annotated[int, Field(description="Page size", ge=1, le=50)] = 20,
        offset: Annotated[int, Field(description="Pagination offset from a previous next_offset", ge=0)] = 0,
    ) -> PaperList:
        def work() -> PaperList:
            resolved = keyword_id
            if keyword is not None:
                match = next(
                    (item for item in library.keyword_stats() if item.query.lower() == keyword.strip().lower()),
                    None,
                )
                if match is None:
                    raise ValueError(f"unknown keyword {keyword!r}; call list_keywords to see saved keywords")
                resolved = match.id
            papers = library.papers(
                keyword_id=resolved,
                query=search or "",
                limit=limit + 1,
                offset=offset,
                include_off_topic=include_off_topic,
            )
            summaries = [PaperSummary.from_paper(paper, include_abstract=include_abstract) for paper in papers]
            return _page(summaries, offset=offset, limit=limit)

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="get_feed",
        description=(
            "Personalized For-you feed: on-topic papers (plus liked/saved ones) ranked by domain "
            "relevance, freshness, keyword overlap and taste (likes, saves, opened abstracts), with "
            "near-duplicates spread out. Each paper carries its rank and human-readable reasons "
            "in why. Downvoted papers are excluded."
        ),
        annotations=_READ_ONLY,
    )
    async def get_feed(
        limit: Annotated[int, Field(description="Page size", ge=1, le=50)] = 20,
        offset: Annotated[int, Field(description="Pagination offset from a previous next_offset", ge=0)] = 0,
        include_abstract: Annotated[
            bool, Field(description="Include each paper's abstract (about 1.5 KB per paper)")
        ] = False,
    ) -> PaperList:
        def work() -> PaperList:
            ranked = library.feed(limit=limit + 1, offset=offset)
            summaries = [
                PaperSummary.from_paper(
                    item.paper,
                    include_abstract=include_abstract,
                    rank=item.rank,
                    why=item.why,
                )
                for item in ranked
            ]
            return _page(summaries, offset=offset, limit=limit)

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="search_arxiv",
        description=(
            "Live arXiv search (results are not stored), newest first. Same query syntax as saved "
            "keywords: plain words are ANDed with synonym expansion, quoted text is a phrase, raw "
            "arXiv syntax passes through. Use update_paper or save_paper to keep a result."
        ),
        annotations=_READ_ONLY_WEB,
    )
    async def search_arxiv(
        query: Annotated[
            str,
            Field(
                description="Query, e.g. 'triton kernel', '\"mega kernel\"', or 'ti:triton AND cat:cs.DC'",
                min_length=1,
                max_length=300,
            ),
        ],
        limit: Annotated[int, Field(description="Page size", ge=1, le=25)] = 10,
        offset: Annotated[int, Field(description="Result offset from a previous next_offset", ge=0)] = 0,
        include_abstract: Annotated[bool, Field(description="Include abstracts; recommended for triage")] = True,
    ) -> PaperList:
        def work() -> PaperList:
            if not query.strip():
                raise ValueError("query must not be blank")
            results = library.search(query, limit=limit + 1, start=offset)
            summaries = [PaperSummary.from_fetched(item, include_abstract=include_abstract) for item in results]
            return _page(summaries, offset=offset, limit=limit)

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="related_papers",
        description=(
            "Papers related to an arXiv id: Semantic Scholar recommendations, falling back to an "
            "arXiv title search when the paper is in the local library."
        ),
        annotations=_READ_ONLY_WEB,
    )
    async def related_papers(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345")],
        limit: Annotated[int, Field(description="Page size", ge=1, le=30)] = 10,
        offset: Annotated[int, Field(description="Result offset from a previous next_offset", ge=0)] = 0,
        include_abstract: Annotated[bool, Field(description="Include abstracts")] = False,
    ) -> PaperList:
        def work() -> PaperList:
            check_arxiv_id(paper_id)
            stored = services.database.papers_by_ids([paper_id])
            title = stored[0].title if stored else ""
            results = library.related(paper_id, title)
            summaries = [
                PaperSummary.from_fetched(item, include_abstract=include_abstract)
                for item in results[offset : offset + limit + 1]
            ]
            return _page(summaries, offset=offset, limit=limit)

        return await asyncio.to_thread(work)

    # ---------- one paper ----------

    @mcp.tool(
        name="get_paper",
        description=(
            "Metadata, abstract, arXiv links and user state for one paper. Looks in the local "
            "library first; if the paper is not stored, fetches its metadata live from arXiv "
            "without storing it (in_library=false)."
        ),
        annotations=_READ_ONLY_WEB,
    )
    async def get_paper(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345 or hep-th/9901001")],
    ) -> PaperDetail:
        def work() -> PaperDetail:
            check_arxiv_id(paper_id)
            stored = services.database.papers_by_ids([paper_id])
            if stored:
                return _paper_detail(services, stored[0], in_library=True)
            paper = library.lookup_paper(paper_id)
            if paper is None:
                raise ValueError(f"arXiv paper {paper_id} was not found")
            return _paper_detail(services, paper, in_library=False)

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="read_paper",
        description=(
            "Read part of a paper's full text extracted from its PDF as reflowed paragraphs "
            "(wrapped lines joined, soft hyphens removed) with '=== Page N ===' markers. Works for "
            "any arXiv id and caches the PDF and text locally. Narrow the read with section=... (a "
            "title from get_paper_outline, includes subsections) or page_start/page_end; then "
            "follow next_char_offset with char_offset=... while truncated is true. Text is empty "
            "for scanned PDFs; use get_page_image for figures, tables, equations or scanned pages."
        ),
        annotations=_WRITE_WEB,
    )
    async def read_paper(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345")],
        section: Annotated[
            str | None,
            Field(
                description=(
                    "Read only this section from get_paper_outline (exact title or substring, "
                    "includes subsections); cannot be combined with page_start/page_end"
                )
            ),
        ] = None,
        page_start: Annotated[
            int | None,
            Field(description="First page to read, 1-based inclusive; default: first page", ge=1),
        ] = None,
        page_end: Annotated[
            int | None,
            Field(description="Last page to read, 1-based inclusive; default: last page", ge=1),
        ] = None,
        char_offset: Annotated[
            int, Field(description="Start character offset within the selected pages", ge=0)
        ] = 0,
        max_chars: Annotated[int, Field(description="Maximum characters to return", ge=1000, le=50000)] = 16000,
        refresh: Annotated[
            bool, Field(description="Re-download the PDF and re-extract the text even when cached")
        ] = False,
    ) -> PaperTextChunk:
        def work() -> PaperTextChunk:
            check_arxiv_id(paper_id)
            if section is not None and (page_start is not None or page_end is not None):
                raise ValueError("pass either section or page_start/page_end, not both")
            from_cache = not refresh and services.texts.is_cached(paper_id)
            full_text = services.texts.get(paper_id, refresh=refresh)
            selected_section: str | None = None
            if section is not None:
                span = find_section(full_text, section)
                if span is None:
                    titles = [entry.title for entry in full_text.outline]
                    hint = (
                        f"; available sections: {', '.join(titles[:25])}"
                        if titles
                        else "; this PDF has no outline (use get_paper_outline or page ranges)"
                    )
                    raise ValueError(f"section {section!r} not found{hint}")
                first_page, last_page = page_range_for_span(full_text, span)
                selected_section = span.title
                document = full_text.as_document()[span.char_start : span.char_end]
            else:
                first_page = 1 if page_start is None else page_start
                last_page = full_text.page_count if page_end is None else page_end
                if first_page > last_page or last_page > full_text.page_count:
                    raise ValueError(
                        f"page range {first_page}-{last_page} is invalid for a {full_text.page_count}-page paper"
                    )
                document = full_text.as_document(first_page, last_page)
            total = len(document)
            start = min(char_offset, total)
            chunk = document[start : start + max_chars]
            next_offset = start + len(chunk)
            truncated = next_offset < total
            stored = services.database.papers_by_ids([paper_id])
            return PaperTextChunk(
                paper_id=paper_id,
                title=stored[0].title if stored else None,
                page_count=full_text.page_count,
                section=selected_section,
                first_page=first_page,
                last_page=last_page,
                total_chars=total,
                char_offset=start,
                text=chunk,
                truncated=truncated,
                next_char_offset=next_offset if truncated else None,
                from_cache=from_cache,
            )

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="get_paper_outline",
        description=(
            "Section outline from the PDF bookmarks: headings with nesting level, 1-based start "
            "page, and character range (char_start/char_end/chars) inside the full read_paper "
            "document. Use title with read_paper(section=...) or the char range to budget context, "
            "and get_paper_outline before reading long papers. has_outline is false when the PDF "
            "has no bookmarks."
        ),
        annotations=_WRITE_WEB,
    )
    async def get_paper_outline(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345")],
    ) -> PaperOutline:
        def work() -> PaperOutline:
            check_arxiv_id(paper_id)
            full_text = services.texts.get(paper_id)
            stored = services.database.papers_by_ids([paper_id])
            spans = section_spans(full_text)
            return PaperOutline(
                paper_id=paper_id,
                title=stored[0].title if stored else None,
                page_count=full_text.page_count,
                has_outline=bool(spans),
                sections=[
                    OutlineSection(
                        level=span.level,
                        title=span.title,
                        page=span.page,
                        char_start=span.char_start,
                        char_end=span.char_end,
                        chars=span.chars,
                    )
                    for span in spans
                ],
            )

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="search_paper",
        description=(
            "Search inside one paper's full text: returns the best matching paragraphs with page "
            "numbers, absolute char offsets and snippets. Use it for targeted questions (for "
            "example where a result, baseline or term appears) before reading only the relevant "
            "part with read_paper(char_offset=...). Matches are idf-weighted term overlaps with a "
            "bonus for exact phrases."
        ),
        annotations=_WRITE_WEB,
    )
    async def search_paper(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345")],
        query: Annotated[
            str,
            Field(description="Terms or phrase to find inside the paper", min_length=2, max_length=300),
        ],
        limit: Annotated[int, Field(description="Maximum matches to return", ge=1, le=20)] = 5,
    ) -> PaperSearchResults:
        def work() -> PaperSearchResults:
            check_arxiv_id(paper_id)
            full_text = services.texts.get(paper_id)
            matches = search_document(
                full_text,
                query,
                limit=limit,
                stopwords=services.policy.ranking.stopwords,
            )
            stored = services.database.papers_by_ids([paper_id])
            return PaperSearchResults(
                paper_id=paper_id,
                title=stored[0].title if stored else None,
                query=query,
                matches=[
                    SearchMatch(
                        page=match.page,
                        char_offset=match.char_offset,
                        snippet=match.snippet,
                        score=match.score,
                    )
                    for match in matches
                ],
            )

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="get_page_image",
        description=(
            "Render one PDF page as an image (WebP, or PNG without Pillow) for visual content: "
            "figures, tables, equations, diagrams and layout. Complements read_paper, which "
            "returns prose text; vision-capable models can inspect the returned image block "
            "directly. Pages are 1-based."
        ),
        annotations=_WRITE_WEB,
        structured_output=False,
    )
    async def get_page_image(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345")],
        page: Annotated[int, Field(description="1-based page number", ge=1)] = 1,
        dpi: Annotated[
            int,
            Field(
                description="Render resolution: 110 is readable, up to 200 for small figures",
                ge=72,
                le=200,
            ),
        ] = 110,
    ) -> Any:
        def work() -> tuple[bytes, str, int]:
            check_arxiv_id(paper_id)
            return services.texts.render_page(paper_id, page, dpi=dpi)

        data, media_type, page_count = await asyncio.to_thread(work)
        image_format = "webp" if media_type == "image/webp" else "png"
        caption = f"{paper_id} page {page}/{page_count} ({len(data) // 1024} KB {image_format})"
        return [Image(data=data, format=image_format), caption]

    @mcp.tool(
        name="update_paper",
        description=(
            "Record user feedback on a paper: save/unsave, mark read/unread, set a note, or vote "
            "(1 like, -1 dislike/hide, 0 clear). Only the fields you pass change. The paper is "
            "imported from arXiv into the library first if it is not stored yet. Setting note or "
            "read on an unsaved paper saves it automatically unless saved=false is passed. "
            "Returns the updated paper with its state."
        ),
        annotations=_WRITE,
    )
    async def update_paper(
        paper_id: Annotated[str, Field(description="arXiv id, e.g. 2401.12345")],
        saved: Annotated[
            bool | None, Field(description="True saves to the reading list, False removes it")
        ] = None,
        read: Annotated[bool | None, Field(description="Mark the saved paper read or unread")] = None,
        vote: Annotated[
            Literal[-1, 0, 1] | None, Field(description="1 = like, -1 = dislike/hide, 0 = clear vote")
        ] = None,
        note: Annotated[
            str | None,
            Field(description="Note text; pass an empty string to clear it", max_length=5000),
        ] = None,
    ) -> PaperDetail:
        def work() -> PaperDetail:
            check_arxiv_id(paper_id)
            if saved is None and read is None and vote is None and note is None:
                raise ValueError("pass at least one of saved, read, vote, note")
            if (note is not None or read is not None) and saved is False:
                raise ValueError("note and read need a saved paper; omit saved or pass saved=true")
            paper = library.ensure_paper(paper_id)
            if vote is not None:
                library.vote(paper_id, vote, None)
            if saved is not None:
                library.save(paper_id, saved=saved, seed=None)
            if note is not None or read is not None:
                if not paper.saved and saved is not True:
                    library.save(paper_id, saved=True, seed=None)
                library.update_saved(paper_id, read=read, note=note)
            refreshed = services.database.papers_by_ids([paper_id])
            if not refreshed:
                raise RuntimeError(f"paper {paper_id} disappeared during update")
            return _paper_detail(services, refreshed[0], in_library=True)

        return await asyncio.to_thread(work)

    # ---------- sync ----------

    @mcp.tool(
        name="get_status",
        description="Fetch and backfill progress, the relevance cutoff, and saved/unread counts.",
        annotations=_READ_ONLY,
    )
    async def get_status() -> StatusInfo:
        def work() -> StatusInfo:
            status = services.sync.status
            counts = services.database.status_counts()
            total = (
                counts.keywords * len(backfill_windows(settings.backfill_since)) if settings.backfill_since else 0
            )
            return StatusInfo(
                running=status.running,
                last_run=status.last_run,
                last_new=status.last_new,
                error=status.error,
                backfill=status.backfill,
                backfill_new=status.backfill_new,
                backfill_progress=f"{counts.backfill_windows}/{total} windows",
                backfill_since=settings.backfill_since,
                min_score=settings.min_score,
                saved=counts.saved,
                unread=counts.unread,
            )

        return await asyncio.to_thread(work)

    @mcp.tool(
        name="trigger_fetch",
        description=(
            "Start an arXiv fetch in the background for all saved keywords, or for one keyword_id. "
            "Returns immediately; poll get_status and then call list_papers for new papers."
        ),
        annotations=_WRITE_WEB,
    )
    async def trigger_fetch(
        keyword_id: Annotated[
            int | None, Field(description="Only fetch this keyword id; omit to fetch all keywords")
        ] = None,
    ) -> FetchResult:
        if services.sync.status.running:
            return FetchResult(started=False, message="a fetch is already running")
        ids = [keyword_id] if keyword_id is not None else None

        def run() -> None:
            services.sync.fetch_all(ids)
            services.feed.warm()

        threading.Thread(target=run, name="mcp-fetch", daemon=True).start()
        return FetchResult(started=True, message="fetch started in the background")

    return mcp
