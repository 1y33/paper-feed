"""ASGI entrypoint: uvicorn app:app (see Dockerfile)."""

import logging
import os

from paperfeed.api import create_app

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO"),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

app = create_app()
