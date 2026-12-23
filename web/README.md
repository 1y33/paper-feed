# Web frontend

React 19 + TypeScript + Vite + Tailwind CSS v4 + shadcn/ui for the GPU Paper Feed backend.
See the [root README](../README.md) for the product overview, Docker usage and MCP docs.

## Commands

    npm install
    npm run dev          # http://localhost:5173, proxies /api to :8000
    npm run typecheck
    npm run lint
    npm run format
    npm run build        # outputs dist/ (served by the backend in Docker)

## Layout

    src/App.tsx                    orchestration only (state, actions, view switching)
    src/components/                app-header, app-sidebar, paper-grid, paper-card, related-sheet
    src/components/ui/             shadcn/ui primitives
    src/hooks/use-server-status.ts status polling (paused while hidden, no-op ticks skipped)
    src/lib/api.ts                 typed API client
    src/lib/copy.ts                all user-facing wording
    src/lib/constants.ts           tunables (page size, poll interval, thumbnail retries)
    src/lib/views.ts / format.ts / visit.ts
    public/                        logo.svg, favicons, PWA icons, site.webmanifest

The MCP server is part of the backend (\`backend/paperfeed/mcp_server.py\`); this package is only
the browser UI.
