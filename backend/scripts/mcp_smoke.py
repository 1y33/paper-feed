"""Smoke-test a running paper-feed MCP server with the official MCP client.

Usage:
    backend/.venv/bin/python backend/scripts/mcp_smoke.py [url]

Defaults to http://127.0.0.1:8787/mcp. Exits non-zero on any failed check.
"""

import asyncio
import sys

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

DEFAULT_URL = "http://127.0.0.1:8787/mcp"
EXPECTED_TOOLS = {
    "list_keywords",
    "add_keyword",
    "remove_keyword",
    "list_papers",
    "get_feed",
    "search_arxiv",
    "related_papers",
    "get_paper",
    "get_paper_outline",
    "get_page_image",
    "search_paper",
    "read_paper",
    "update_paper",
    "get_status",
    "trigger_fetch",
}


async def run(url: str) -> int:
    async with streamable_http_client(url) as (read, write, _):
        async with ClientSession(read, write) as session:
            info = await session.initialize()
            print(f"connected: {info.serverInfo.name} {info.serverInfo.version}")

            tools = await session.list_tools()
            names = {tool.name for tool in tools.tools}
            missing = EXPECTED_TOOLS - names
            if missing:
                print(f"FAIL missing tools: {sorted(missing)}")
                return 1
            print(f"tools ({len(names)}): {', '.join(sorted(names))}")
            for tool in tools.tools:
                has_output = bool(tool.outputSchema) or tool.name == "get_page_image"
                if not tool.description or not has_output:
                    print(f"FAIL tool {tool.name} lacks description or output schema")
                    return 1

            for name, arguments in (
                ("get_status", {}),
                ("list_keywords", {}),
                ("list_papers", {"limit": 2}),
                ("get_feed", {"limit": 2}),
            ):
                result = await session.call_tool(name, arguments)
                if result.isError:
                    print(f"FAIL {name}: {result.content}")
                    return 1
                structured = result.structuredContent or {}
                print(f"- {name}: ok ({len(structured)} fields)")
                if name == "list_papers":
                    print("  newest:", [paper["id"] for paper in structured.get("papers", [])])

            papers = await session.call_tool("list_papers", {"limit": 1})
            items = (papers.structuredContent or {}).get("papers", [])
            if items:
                paper_id = items[0]["id"]
                detail = await session.call_tool("get_paper", {"paper_id": paper_id})
                print(
                    f"- get_paper({paper_id}): ok, in_library={(detail.structuredContent or {}).get('in_library')}"
                )
                chunk = await session.call_tool("read_paper", {"paper_id": paper_id, "max_chars": 1500})
                data = chunk.structuredContent or {}
                print(
                    f"- read_paper({paper_id}): ok, page_count={data.get('page_count')} "
                    f"total_chars={data.get('total_chars')} truncated={data.get('truncated')} "
                    f"from_cache={data.get('from_cache')}"
                )
                outline = await session.call_tool("get_paper_outline", {"paper_id": paper_id})
                sections = (outline.structuredContent or {}).get("sections", [])
                print(f"- get_paper_outline({paper_id}): ok, sections={len(sections)}")
                found = await session.call_tool(
                    "search_paper", {"paper_id": paper_id, "query": "kernel", "limit": 2}
                )
                matches = (found.structuredContent or {}).get("matches", [])
                print(f"- search_paper({paper_id}): ok, matches={len(matches)}")
                image = await session.call_tool("get_page_image", {"paper_id": paper_id, "page": 1, "dpi": 90})
                kinds = [block.type for block in image.content]
                print(f"- get_page_image({paper_id}): ok, content={kinds}, isError={image.isError}")
    print("MCP smoke test passed")
    return 0


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_URL
    return asyncio.run(run(url))


if __name__ == "__main__":
    sys.exit(main())
