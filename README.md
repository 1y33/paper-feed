# GPU Paper Feed

[![CI](https://github.com/1y33/paper-feed/actions/workflows/ci.yml/badge.svg)](https://github.com/1y33/paper-feed/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

Self-hosted arXiv paper feed: save keywords, fetch new papers automatically, rank them into a
"For you" feed, preview each paper's first page, and let AI agents browse, search and read whole
papers over MCP. Runs as one Docker container with a single `./data` volume.

## Run
    docker compose up -d --build     # → http://localhost:8787

Data (SQLite + previews) lives in `./data`. The container restarts on its own
(`restart: unless-stopped`), reports health via `/api/health`, and keeps its logs bounded.

## What lives where

    data/papers.db        SQLite (WAL): papers, keywords, votes, saved list, notes, backfill progress
    data/thumbs/*.webp    rendered first-page previews, one file per paper
    data/text/*.json      reflowed full text + outline per paper (created the first time a paper is read)
    data/pdfs/*.pdf       cached PDF of papers that were read (for outlines and page images)

All of it lives under the bind-mounted `./data` directory, so it survives image rebuilds and a backup
is a directory copy. Previews and texts stay out of SQLite on purpose: the database stays small, both
are immutable once written (previews are served with a one-year cache header, no database query), and
the filesystem stores can later be swapped for another `ThumbnailStore` / `TextStore` implementation.
Back up with the container stopped, or with `sqlite3 data/papers.db ".backup 'papers.db.bak'"` while
it runs.

## Architecture

    backend/app.py                ASGI entrypoint (uvicorn app:app)
    backend/paperfeed/
      api.py                    FastAPI app factory, routes, gzip middleware, lifespan/threads, MCP mount
      services.py               object graph shared by the HTTP app, background jobs and MCP
      schemas.py                Pydantic request/response contracts
      library.py                use cases: keywords, papers, votes, saved list, bibtex, search, related
      feed.py                   ranked-feed cache (content snapshot + interaction state)
      ranking.py                tf-idf taste profile, freshness, keyword overlap, MMR diversity
      database.py               SQLite schema, migrations, all SQL
      arxiv.py                  arXiv/Semantic Scholar client behind the ArxivSource interface
      sync.py                   periodic fetch + resumable quarterly backfill, sync status
      thumbs.py                 ThumbnailStore interface, filesystem store, background renderer
      fulltext.py               PDF cache, reflowed text + outline extraction, page images
      mcp_server.py             MCP tools; mcp_models.py has their typed input/output schemas
      mcp_stdio.py              stdio MCP entrypoint for agents that launch a command
      policy.py / policy.toml   editable domain policy (keywords, query expansion, relevance, ranking)
      settings.py               runtime settings from environment variables
    web/src/
      App.tsx                   orchestration only
      components/               header, sidebar, paper grid, paper card, related sheet
      hooks/                    status polling
      lib/                      API client, copy (all UI strings), constants, view/time helpers

## Policy (no code edits needed)

`backend/paperfeed/policy.toml` holds the domain data: default keywords, arXiv query phrases and
synonym expansions, relevance tiers and ranking weights. Copy it, change what you want, and point
the container at the copy:

    volumes:
      - ./data:/data
      - ./my-policy.toml:/policy.toml:ro
    environment:
      POLICY_FILE: /policy.toml

Overrides are deep-merged over the bundled defaults (lists replace, tables merge). Changing the
relevance tiers re-scores stored papers once on the next start; other changes apply on the next
fetch or feed rebuild. A malformed policy fails startup naming the offending key.

## MCP (agent access)

The same container exposes a Model Context Protocol server so agents can browse the feed, add
keywords, read whole papers and record notes:

- **Streamable HTTP**: `http://127.0.0.1:8787/mcp` (stateless JSON responses; allowed Host headers
  are loopback and the compose service name).
- **stdio**: `docker exec -i paper-feed-paper-feed-1 python -m paperfeed.mcp_stdio` for clients that
  launch a command; it shares `/data` with the HTTP app.

Every tool has described arguments and a typed output schema; list tools return a `PaperList` page
with `has_more` / `next_offset`.

| Tool | Purpose |
| --- | --- |
| `list_keywords` | saved keywords with total and on-topic paper counts |
| `add_keyword` | add a keyword and start a background fetch (same query syntax as the UI) |
| `remove_keyword` | remove a keyword and its orphaned papers, previews and cached texts |
| `list_papers` | newest library papers; filter by `keyword`, `keyword_id`, `search`; optional abstracts |
| `get_feed` | ranked For-you feed with `rank` and `why` |
| `search_arxiv` | live arXiv search (not stored), abstracts on by default |
| `related_papers` | Semantic Scholar recommendations with arXiv title fallback |
| `get_paper` | metadata, abstract, links and user state; fetches live metadata for unstored ids |
| `get_paper_outline` | section outline from PDF bookmarks with pages and char ranges (`char_start`/`char_end`/`chars`) |
| `read_paper` | reflowed full text in chunks; target a section (`section=...`), page range (`page_start`/`page_end`) or `char_offset`/`next_char_offset` |
| `search_paper` | in-paper search: best matching paragraphs with page numbers, char offsets and snippets |
| `get_page_image` | renders one PDF page as an image (WebP/PNG) for figures, tables, equations, layout |
| `update_paper` | save/unsave, read/unread, note, vote; imports unstored papers from arXiv |
| `get_status` | fetch/backfill progress and library counts |
| `trigger_fetch` | start a background fetch for all or one keyword |

Typical agent flow: `list_keywords` -> `list_papers(keyword=...)` or `get_feed` -> `get_paper` ->
`get_paper_outline` -> `read_paper(section=...)` or `search_paper(...)` -> discuss;
`update_paper` records notes or votes.

Best context per paper (hierarchical, cheapest first):

1. `get_paper` gives title, authors, abstract and arXiv links: enough to triage. List tools omit
   abstracts by default, so scanning many papers stays cheap.
2. `get_paper_outline` returns the PDF bookmark outline with page numbers and exact character
   ranges (`char_start`/`char_end`/`chars`), so an agent can budget context and jump to
   Introduction/Method/Results instead of reading linearly. Parents include their subsections.
3. `search_paper(paper_id, query)` ranks paragraphs inside the paper (idf-weighted term overlap
   plus exact-phrase bonus) and returns page, absolute `char_offset` and a snippet; an agent can
   answer "where is X reported?" and then read just that paragraph with `read_paper(char_offset=...)`.
4. `read_paper` reads what is needed: a named `section` (title or substring from the outline), a
   `page_start`/`page_end` range, or `char_offset`/`next_char_offset` chunks. Text is cleaned and
   reflowed per paragraph block (PyMuPDF block mode): NFKC folds ligatures (`ﬁ` -> `fi`) and styled
   math letters (`ℓ` -> `l`, `ℝ` -> `R`, `𝑝` -> `p`; `x²` -> `x2`) to plain characters, soft
   hyphens and line-wrap hyphens are removed, control, private-use, zero-width and replacement
   characters are stripped, exotic spaces become plain spaces, and `=== Page N ===` markers are
   kept. Math operators (`∑ ≤ ⊗ ∂`), Greek letters and accents are preserved; equations stay
   approximate, so use `get_page_image` for exact formulas. Text is empty
   for scanned/image-only PDFs. PDFs and texts are cached (`data/pdfs`, `data/text` with outline),
   deduplicated across concurrent reads, refreshed with `refresh=true`, and deleted with the paper;
   old text caches are invalidated automatically by a format version.
5. `get_page_image` renders any page at 72-200 dpi as a real MCP image block plus caption, so
   vision-capable models can read figures, tables, equations and layout (or scanned pages) only
   for the pages that need it.

This keeps context small and accurate: metadata/abstract for triage, outline for navigation,
retrieval for targeted questions, text chunks for prose, and an image only where visuals matter.
Independent papers or page ranges can be fetched in parallel (Fabric `Promise.all`); the server
deduplicates downloads per paper with a lock.

### Test it

The repo ships project configs for Claude Code (`.mcp.json`) and Pi (`.pi/mcp.json`, needs project
trust). Register the running server once per agent:

    pi mcp add paper-feed --url http://127.0.0.1:8787/mcp
    claude mcp add --transport http paper-feed http://127.0.0.1:8787/mcp
    codex mcp add paper-feed --url http://127.0.0.1:8787/mcp

Then run the live smoke test with the official MCP client:

    backend/.venv/bin/python backend/scripts/mcp_smoke.py

It connects, checks that all 15 tools expose descriptions and schemas, calls
`get_status`/`list_keywords`/`list_papers`/`get_feed`, fetches one paper, reads a text chunk, its
outline and renders a page image. In Pi, `/mcp` (or `/reload` after editing `mcp.json`) shows the
connection and tools.

### Pi Fabric and chained calls

Pi Fabric's MCP runtime reads `~/.mcporter/mcporter.json` (and imports other agent configs), so one
entry is enough for `fabric_exec` programmes:

    {
      "mcpServers": {
        "paper-feed": { "baseUrl": "http://127.0.0.1:8787/mcp" }
      }
    }

Inside `fabric_exec` the tools are `mcp.paper_feed.<tool>(args)` (or exact names via
`mcp.call({ server: "paper-feed", tool: "read_paper", args })`); discovery refs look like
`mcp.paper-feed.read_paper` and `tools.describe` returns their full input and output schemas.
Call `mcp.reload()` after editing mcporter config. Chaining is plain TypeScript — loops, parallel
calls and filtering across tools in one programme:

    const feed = await mcp.paper_feed.get_feed({ limit: 5 })
    const top = feed.structuredContent.papers[0]
    const chunk = await mcp.paper_feed.read_paper({ paper_id: top.id, max_chars: 8000 })
    return { title: top.title, text: chunk.structuredContent.text.slice(0, 500) }

Fabric can instead borrow Pi's own connection with `{"mcp": {"nativeServers": ["paper-feed"]}}` in
Fabric configuration (run `/reload` in Pi, then `/fabric reload`).

## Configuration

All variables also accept a `PAPERFEED_` prefix (e.g. `PAPERFEED_MIN_SCORE`); the unprefixed names
below keep working.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DATA_DIR` | `./data` | directory for `papers.db` and thumbnails (container: `/data`) |
| `STATIC_DIR` | `web/dist` | built frontend (container sets `/app/static`) |
| `POLICY_FILE` | unset | optional policy override file |
| `FETCH_INTERVAL_HOURS` | `3` | how often saved keywords are fetched |
| `MAX_PER_KEYWORD` | `100` | newest papers requested per keyword per fetch |
| `BACKFILL_SINCE` | `2023` | year to backfill history to; `0` disables the backfill |
| `BACKFILL_PAGE` | `500` | arXiv page size while backfilling |
| `MIN_SCORE` | `10` | relevance cutoff for "on-topic" |
| `HALF_LIFE_DAYS` | policy (`7`) | feed freshness decay |
| `THUMB_WORKERS` | `3` | background preview renderers |
| `THUMB_PREFETCH` | `120` | newest on-topic papers pre-rendered at startup; `0` = off |
| `THUMB_DPI` / `THUMB_QUALITY` | `80` / `72` | preview resolution and WebP quality |
| `ARXIV_MIN_INTERVAL_SECONDS` | `3` | spacing between arXiv API calls |
| `FETCH_RETRY_DELAY_SECONDS` | `10` | wait before retrying a failed fetch |

## Why it feels fast

- page queries use index-ordered scans with correlated lookups: `GET /api/papers` is under 1 ms
  instead of scanning and grouping the whole table (~11 ms before)
- the ranked feed keeps a content snapshot separate from interaction state: a vote/save/open re-reads
  only feedback/saved/seen (0.2 ms) and re-ranks in ~30 ms instead of ~220 ms; a cached page request
  is a slice plus one 60-id hydration (~1 ms). First builds are warmed in the background at startup
  and after every fetch
- the MMR diversity pass propagates similarities through an inverted index over the top candidates'
  sketches instead of dotting every candidate pair
- previews render in a background worker pool: `/api/feed` never waits on arXiv, missing previews
  report 404 until ready, and the browser retries with backoff so the grid paints immediately
- arXiv/Semantic Scholar/PDF requests reuse one keep-alive HTTP connection per worker thread (~60 ms
  per PDF instead of ~220 ms for a fresh TLS handshake), while the Atom API still throttles queries
  to `ARXIV_MIN_INTERVAL_SECONDS`
- previews are WebP (~3x smaller than PNG) and legacy PNGs are converted once at startup
- JSON/JS/CSS responses are gzipped (~4x smaller); images, PDFs and MCP event streams pass untouched
- `dist/assets/*` are served `immutable` and `index.html` revalidates, so reloads are cheap
- the frontend memoizes paper cards, keeps action callbacks stable, skips no-op status updates and
  loads the related sheet on demand; full paper texts are cached on disk after the first read
- stored papers are re-scored only when the relevance policy changes (startup is instant instead of
  ~6s), and the browser polls status every 15s only while the tab is visible

## Keywords
- `cuda moe`: all words must match (`all:cuda AND all:moe`)
- `"mega kernel" gpu`: quoted text is matched as a phrase
- `ti:triton AND cat:cs.DC`: raw arXiv query syntax is passed through unchanged

## For you feed
Ranked by `(0.5 + 3·domain + keyword overlap + 2·taste) / (1 + age / HALF_LIFE_DAYS)`, then
de-duplicated:
- **Domain ★**: GPU/kernel/compiler term weights from `policy.toml`, squashed to 0..1 so ★60 still
  beats ★40
- **Keyword overlap**: +0.4 for each extra saved keyword that found the paper
- **Taste**: 👍 and saved papers (weight 1), opened abstracts (0.3) and 👎 (-0.5) build a tf-idf
  profile; similar papers move up or down, and the card says which liked paper it resembles. 👎 also
  hides the paper.
- **Freshness**: hyperbolic decay, so a strong paper from two weeks ago can still beat a weak one
  from today
- **Already handled**: papers you voted, saved or opened sink (×0.4)
- **Diversity**: near-duplicates in the top 150 are spread out (MMR)

## Timeline

The **Timeline** button in the header groups every paper list (For you, Latest, keyword, search and
Saved) by publication day, newest first, with a divider per day such as
`Today · Tue, Dec 22, 2026   12 papers` so you can see what was posted each day. The preference is
remembered in the browser.

## Saved papers
Bookmark any card (or press `s` with the abstract open). The **Saved** view has To read / Read tabs,
a note per paper, and **Export BibTeX** (`/api/saved/export.bib`). Saving counts as a 👍 for ranking.
Shortcuts: `/` search, `d` theme.

## Contributing

Issues and PRs are welcome. CI runs `ruff`, `mypy`, `pytest`, the web type check/lint/build and a
Docker build; run the same checks locally before opening a PR:

    cd backend
    .venv/bin/ruff check . && .venv/bin/ruff format --check .
    .venv/bin/mypy
    .venv/bin/python -m pytest

    cd web
    npm run typecheck && npm run lint && npm run build

Most tuning is data, not code: keywords, query expansion, relevance tiers and ranking weights live
in `backend/paperfeed/policy.toml`; a new MCP tool is one decorated function in `mcp_server.py`
plus a response model in `mcp_models.py`.

## License

[MIT](LICENSE) © 2026 Catalin Milu

    uv venv && uv pip install -r requirements.txt -r requirements-dev.txt
    .venv/bin/uvicorn app:app --reload

    cd web
    npm install
    npm run dev            # proxies /api → :8000

Checks:

    cd backend
    .venv/bin/python -m pytest
    .venv/bin/ruff check .
    .venv/bin/ruff format --check .
    .venv/bin/mypy

    cd web
    npm run typecheck && npm run lint && npm run build
