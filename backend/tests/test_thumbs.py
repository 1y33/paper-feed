import time

import pytest
from conftest import sample_pdf

from paperfeed.thumbs import FilesystemThumbnailStore, ThumbnailRenderer, ThumbnailService

try:
    from PIL import Image
except ImportError:
    Image = None


def test_store_roundtrip_and_delete(tmp_path):
    store = FilesystemThumbnailStore(tmp_path / "thumbs")
    assert store.get("2401.12345") is None
    assert store.exists("2401.12345") is False

    store.put("2401.12345", b"fake-image-bytes", "image/webp")
    assert store.exists("2401.12345") is True
    assert store.get("2401.12345") == (b"fake-image-bytes", "image/webp")
    assert not list((tmp_path / "thumbs").glob("*.tmp"))

    store.put("hep-th/9901001", b"png-bytes", "image/png")
    assert store.get("hep-th/9901001") == (b"png-bytes", "image/png")

    store.delete("2401.12345")
    assert store.exists("2401.12345") is False
    store.delete("2401.12345")  # deleting a missing preview is not an error


def test_renderer_produces_a_preview():
    data, media_type = ThumbnailRenderer(dpi=72, quality=70).render(sample_pdf())
    assert len(data) > 500
    if Image is not None:
        assert media_type == "image/webp" and data[:4] == b"RIFF"
    else:
        assert media_type == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n"


def test_service_renders_once_and_deduplicates_jobs(tmp_path):
    calls: list[str] = []
    store = FilesystemThumbnailStore(tmp_path / "thumbs")
    service = ThumbnailService(
        store=store,
        renderer=ThumbnailRenderer(dpi=72, quality=70),
        fetch_pdf=lambda paper_id: calls.append(paper_id) or sample_pdf(),
        workers=2,
    )
    try:
        assert service.read("2401.00123") is None  # never waits on arXiv
        service.ensure("2401.00123")
        service.ensure("2401.00123")  # already queued
        service.ensure_many(["2401.00123", "hep-th/9901001"])
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not (store.exists("2401.00123") and store.exists("hep-th/9901001")):
            time.sleep(0.05)
        assert store.exists("2401.00123") and store.exists("hep-th/9901001")
        assert calls.count("2401.00123") == 1
        assert service.read("2401.00123") is not None
    finally:
        service.shutdown()


def test_failed_render_leaves_no_preview_and_retries(tmp_path):
    attempts: list[str] = []

    def fetch(paper_id: str) -> bytes:
        attempts.append(paper_id)
        if len(attempts) == 1:
            raise RuntimeError("arxiv hiccup")
        return sample_pdf()

    store = FilesystemThumbnailStore(tmp_path / "thumbs")
    service = ThumbnailService(
        store=store,
        renderer=ThumbnailRenderer(dpi=72, quality=70),
        fetch_pdf=fetch,
        workers=1,
    )
    try:
        service.ensure("2401.00999")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not attempts:
            time.sleep(0.02)
        time.sleep(0.1)
        assert not store.exists("2401.00999")
        assert not list((tmp_path / "thumbs").glob("*.tmp"))

        service.ensure("2401.00999")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and not store.exists("2401.00999"):
            time.sleep(0.05)
        assert store.exists("2401.00999")
    finally:
        service.shutdown()


@pytest.mark.skipif(Image is None, reason="Pillow is required for WebP conversion")
def test_upgrade_converts_legacy_png_previews(tmp_path):
    root = tmp_path / "thumbs"
    root.mkdir()
    Image.new("RGB", (40, 60), "white").save(root / "2401.12345.png", "PNG")
    (root / "2401.00000.png").write_bytes(b"")  # corrupt leftovers are dropped

    store = FilesystemThumbnailStore(root)
    store.upgrade(quality=72)

    assert (root / "2401.12345.webp").exists()
    assert not (root / "2401.12345.png").exists()
    assert not (root / "2401.00000.png").exists()
    found = store.get("2401.12345")
    assert found is not None and found[1] == "image/webp"
