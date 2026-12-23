"""Stdio MCP entrypoint: python -m paperfeed.mcp_stdio.

Useful from an agent that launches stdio servers, e.g.
    docker exec -i paper-feed-paper-feed-1 python -m paperfeed.mcp_stdio
It shares the container's /data volume with the HTTP app; each process keeps its own caches.
"""

import logging

from .mcp_server import create_mcp
from .services import build_services
from .settings import load_settings


def main() -> None:
    logging.basicConfig(level="INFO", format="%(asctime)s %(levelname)s %(name)s %(message)s")
    services = build_services(load_settings())
    services.database.initialize(
        relevance=services.policy.relevance,
        default_keywords=services.policy.queries.default_keywords,
    )
    create_mcp(services).run(transport="stdio")


if __name__ == "__main__":
    main()
