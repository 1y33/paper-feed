"""Thumbnail storage and background rendering.

Previews live in a ThumbnailStore. The default backend keeps them as files under DATA_DIR/thumbs:
the mounted data volume survives rebuilds, the SQLite database stays small, serving is a plain
file read, and backing up the library is copying one directory. A SQLite-blob or object-store
backend only needs another ThumbnailStore implementation wired in build_services().
"""

import io
import logging
import os
import threading
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pymupdf

try:  # WebP previews; without Pillow we fall back to PNG
    from PIL import Image
except ImportError:  # pragma: no cover
    Image = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class ThumbnailStore(ABC):
    """Where rendered first-page previews live."""

    @abstractmethod
    def get(self, paper_id: str) -> tuple[bytes, str] | None:
        """Return (image bytes, media type), or None when no preview exists yet."""

    @abstractmethod
    def exists(self, paper_id: str) -> bool:
        """Whether a preview is available to serve."""

    @abstractmethod
    def put(self, paper_id: str, data: bytes, media_type: str) -> None:
        """Store a preview; readers never observe a partially written one."""

    @abstractmethod
    def delete(self, paper_id: str) -> None:
        """Remove a preview if present; a missing preview is not an error."""

    def upgrade(self, *, quality: int) -> None:  # noqa: B027 - optional maintenance hook
        """One-time maintenance run at startup; backends with nothing to migrate do nothing."""


class FilesystemThumbnailStore(ThumbnailStore):
    """Atomic files under one directory, stored as WebP (PNG when Pillow is unavailable)."""

    def __init__(self, root: Path):
        self._root = root

    def _find(self, paper_id: str) -> Path | None:
        base = paper_id.replace("/", "_")
        for extension in (".webp", ".png"):
            path = self._root / (base + extension)
            if path.exists():
                return path
        return None

    def get(self, paper_id: str) -> tuple[bytes, str] | None:
        path = self._find(paper_id)
        if path is None:
            return None
        media_type = "image/webp" if path.suffix == ".webp" else "image/png"
        return path.read_bytes(), media_type

    def exists(self, paper_id: str) -> bool:
        return self._find(paper_id) is not None

    def put(self, paper_id: str, data: bytes, media_type: str) -> None:
        extension = ".webp" if media_type == "image/webp" else ".png"
        base = paper_id.replace("/", "_")
        self._root.mkdir(parents=True, exist_ok=True)
        temporary = self._root / f"{base}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(temporary, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self._root / (base + extension))
        finally:
            temporary.unlink(missing_ok=True)

    def delete(self, paper_id: str) -> None:
        base = paper_id.replace("/", "_")
        for extension in (".webp", ".png"):
            (self._root / (base + extension)).unlink(missing_ok=True)

    def upgrade(self, *, quality: int) -> None:
        """Convert previews cached as PNG by older versions to WebP."""
        if Image is None or not self._root.exists():
            return
        for legacy in self._root.glob("*.png"):
            temporary = legacy.with_suffix(".conv.tmp")
            try:
                if not legacy.stat().st_size:
                    legacy.unlink(missing_ok=True)
                    continue
                with Image.open(legacy) as image:
                    image.save(temporary, "WEBP", quality=quality, method=4)
                temporary.replace(legacy.with_suffix(".webp"))
                legacy.unlink(missing_ok=True)
            except OSError:
                logger.warning("thumbnail migration failed", extra={"file": legacy.name}, exc_info=True)
                temporary.unlink(missing_ok=True)


class ThumbnailRenderer:
    """Renders the first PDF page to a WebP preview (PNG when Pillow is unavailable)."""

    def __init__(self, *, dpi: int, quality: int):
        self._dpi = dpi
        self._quality = quality

    def render(self, pdf: bytes) -> tuple[bytes, str]:
        with pymupdf.open(stream=pdf, filetype="pdf") as document:
            pixmap = document[0].get_pixmap(dpi=self._dpi)  # RGB, no alpha
            if Image is None:
                return pixmap.tobytes("png"), "image/png"
            buffer = io.BytesIO()
            Image.frombytes("RGB", (pixmap.width, pixmap.height), pixmap.samples).save(
                buffer, "WEBP", quality=self._quality, method=4
            )
            return buffer.getvalue(), "image/webp"


class ThumbnailService:
    """Queues first-page rendering off the request path.

    Rendering needs the whole PDF (0.3-5s), so /thumb reports "not ready" instead of making a request
    wait on arXiv: a small worker pool renders in the background and the frontend retries with
    backoff. Rendering is idempotent, so duplicate requests collapse into one job.
    """

    def __init__(
        self,
        *,
        store: ThumbnailStore,
        renderer: ThumbnailRenderer,
        fetch_pdf: Callable[[str], bytes],
        workers: int,
    ):
        self._store = store
        self._renderer = renderer
        self._fetch_pdf = fetch_pdf
        self._workers = workers
        self._lock = threading.Lock()
        self._pending: set[str] = set()
        self._pool: ThreadPoolExecutor | None = None

    def read(self, paper_id: str) -> tuple[bytes, str] | None:
        return self._store.get(paper_id)

    def delete(self, paper_id: str) -> None:
        self._store.delete(paper_id)

    def upgrade(self, *, quality: int) -> None:
        self._store.upgrade(quality=quality)

    def ensure(self, paper_id: str) -> None:
        """Queue rendering if the preview is missing and not already queued."""
        if self._store.exists(paper_id):
            return
        with self._lock:
            if paper_id in self._pending:
                return
            self._pending.add(paper_id)
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=self._workers, thread_name_prefix="thumb")
            pool = self._pool
        try:
            pool.submit(self._render, paper_id)
        except RuntimeError:  # executor already shut down
            with self._lock:
                self._pending.discard(paper_id)

    def ensure_many(self, paper_ids: Iterable[str]) -> None:
        for paper_id in paper_ids:
            self.ensure(paper_id)

    def _render(self, paper_id: str) -> None:
        try:
            if self._store.exists(paper_id):  # rendered while this job was queued
                return
            data, media_type = self._renderer.render(self._fetch_pdf(paper_id))
            self._store.put(paper_id, data, media_type)
        except Exception as error:  # noqa: BLE001 - any failure is retried on the next page view
            logger.warning("thumbnail render failed for %s: %s", paper_id, error)
        finally:
            with self._lock:
                self._pending.discard(paper_id)

    def shutdown(self) -> None:
        """Cancel queued renders; running jobs finish on their daemon-backed threads."""
        with self._lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
