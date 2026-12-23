import pymupdf
import pytest
from conftest import sample_pdf

from paperfeed.errors import InvalidArxivId, UpstreamError
from paperfeed.fulltext import (
    FilesystemPdfStore,
    FilesystemTextStore,
    FullText,
    FullTextService,
    OutlineEntry,
    extract_document,
    find_section,
    normalize_text,
    page_range_for_span,
    search_document,
    section_spans,
)

try:
    from PIL import Image
except ImportError:
    Image = None


def _layout_pdf() -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), "We present an optimiza-")
    page.insert_text((72, 84), "tion of kernel fusion.")
    page.insert_text((72, 160), "Independent second paragraph.")
    document.set_toc([[1, "Introduction", 1], [2, "Details", 1]])
    return document.tobytes()


def test_store_roundtrip_and_delete(tmp_path):
    store = FilesystemTextStore(tmp_path / "text")
    assert store.get("2401.12345") is None
    assert not store.exists("2401.12345")

    outline = (OutlineEntry(level=1, title="Introduction", page=1),)
    store.put("2401.12345", FullText("2401.12345", ("page one", "page two"), outline))
    assert store.exists("2401.12345")
    loaded = store.get("2401.12345")
    assert loaded is not None
    assert loaded.pages == ("page one", "page two")
    assert loaded.page_count == 2
    assert loaded.outline == outline
    assert "=== Page 2 ===\npage two" in loaded.as_document()
    assert "=== Page 1 ===" not in loaded.as_document(2, 2)

    store.put("hep-th/9901001", FullText("hep-th/9901001", ("x",)))
    other = store.get("hep-th/9901001")
    assert other is not None and other.pages == ("x",) and other.outline == ()

    store.delete("2401.12345")
    assert store.get("2401.12345") is None
    assert not list((tmp_path / "text").glob("*.tmp"))


def test_corrupt_or_outdated_cache_file_is_discarded(tmp_path):
    root = tmp_path / "text"
    root.mkdir()
    (root / "2401.12345.json").write_text("{not json", encoding="utf-8")
    (root / "2401.99999.json").write_text('{"paper_id": "2401.99999", "pages": ["old format"]}', encoding="utf-8")
    store = FilesystemTextStore(root)
    assert store.get("2401.12345") is None
    assert not (root / "2401.12345.json").exists()
    assert store.get("2401.99999") is None  # pre-outline/version format is re-extracted
    assert not (root / "2401.99999.json").exists()


def test_extract_reflows_paragraphs_dehyphenates_and_reads_outline():
    document = extract_document("2401.12345", _layout_pdf())
    assert document.page_count == 1
    text = document.pages[0]
    assert "optimization of kernel fusion." in text
    assert "optimiza-" not in text
    assert "Independent second paragraph." in text
    assert [entry.title for entry in document.outline] == ["Introduction", "Details"]
    assert [entry.level for entry in document.outline] == [1, 2]
    assert all(entry.page == 1 for entry in document.outline)


def test_extract_rejects_corrupt_pdf():
    with pytest.raises(UpstreamError, match="could not read PDF"):
        extract_document("2401.12345", b"not a pdf")


def test_service_caches_text_pdf_and_renders_pages(tmp_path):
    calls: list[str] = []

    class FakePdfSource:
        def fetch_pdf(self, paper_id: str) -> bytes:
            calls.append(paper_id)
            return _layout_pdf()

    text_store = FilesystemTextStore(tmp_path / "text")
    pdf_store = FilesystemPdfStore(tmp_path / "pdfs")
    service = FullTextService(store=text_store, pdf_store=pdf_store, arxiv=FakePdfSource())

    first = service.get("2401.12345")
    assert "optimization of kernel fusion." in first.pages[0]
    assert service.is_cached("2401.12345")
    assert pdf_store.exists("2401.12345")
    assert calls == ["2401.12345"]

    service.get("2401.12345")
    service.pdf("2401.12345")
    assert calls == ["2401.12345"]  # text and PDF served from cache

    service.get("2401.12345", refresh=True)
    assert calls == ["2401.12345", "2401.12345"]

    data, media_type, page_count = service.render_page("2401.12345", 1, dpi=90)
    assert page_count == 1 and len(data) > 200
    assert media_type in ("image/webp", "image/png")
    if Image is not None:
        assert media_type == "image/webp" and data[:4] == b"RIFF"
    with pytest.raises(ValueError, match="out of range"):
        service.render_page("2401.12345", 2, dpi=90)

    service.delete("2401.12345")
    assert not text_store.exists("2401.12345")
    assert not pdf_store.exists("2401.12345")

    with pytest.raises(InvalidArxivId):
        service.get("../etc/passwd")


def test_extract_document_reads_text_layer_of_generated_pdf():
    full = extract_document("2401.12345", sample_pdf())
    assert full.page_count == 1
    assert "Sample paper first page" in full.pages[0]


def test_normalize_text_cleans_pdf_oddities():
    raw = "ﬁne\u00a0kernel\u00adization\x00 \ufffd \ue000 𝑝𝑟𝑒𝑓𝑖𝑙𝑙 ₂ µ \u200bend"
    cleaned = normalize_text(raw)
    assert "fine kernelization" in cleaned
    assert "prefill" in cleaned  # math italic letters folded to ASCII
    assert all(char not in cleaned for char in ("\u00a0", "\x00", "\ufffd", "\ue000", "\u200b"))
    assert "\u00ad" not in cleaned
    assert normalize_text("a\n b\tc").count("\n") == 1
    assert "\n" in normalize_text("line one\nline two")


def test_normalize_text_preserves_math_symbols():
    operators = "∑∫≤≥≠≈×±−∞∂∇⊗⊕⋅∈∼→←"
    greek = "αβγλμπτρη"
    assert operators in normalize_text(operators)
    assert greek in normalize_text(greek)
    assert "μ" in normalize_text("µ")  # micro sign folds to Greek mu
    assert "→" in normalize_text("a→b")


def _synthetic_full_text() -> FullText:
    page_one = "1 Introduction\n\nTransformer kernels fuse attention operations."
    page_two = (
        "2 Method\n\nWe describe the fused kernel schedule and tiling.\n\n"
        "2.1 Details\n\nTiling uses shared memory."
    )
    page_three = "3 Results\n\nOur fused kernel reaches 1.5x speedup on H100."
    return FullText(
        "2401.12345",
        (page_one, page_two, page_three),
        (
            OutlineEntry(1, "Introduction", 1),
            OutlineEntry(1, "Method", 2),
            OutlineEntry(2, "Details", 2),
            OutlineEntry(1, "Results", 3),
        ),
    )


def test_section_spans_place_sections_and_parents_include_subsections():
    full = _synthetic_full_text()
    document = full.as_document()
    spans = section_spans(full)
    assert [span.title for span in spans] == ["Introduction", "Method", "Details", "Results"]
    by_title = {span.title: document[span.char_start : span.char_end] for span in spans}
    assert "Transformer kernels" in by_title["Introduction"]
    assert "fused kernel schedule" in by_title["Method"]
    assert "Tiling uses shared memory." in by_title["Method"]  # subsection included in parent
    assert "Details" in by_title["Details"]
    assert "fused kernel schedule" not in by_title["Details"]
    assert "1.5x speedup" in by_title["Results"]
    assert all(span.chars > 0 for span in spans)
    assert find_section(full, "method").title == "Method"  # type: ignore[union-attr]
    assert find_section(full, "deta").title == "Details"  # type: ignore[union-attr]
    assert find_section(full, "nope") is None
    method = find_section(full, "Method")
    assert method is not None and page_range_for_span(full, method) == (2, 2)
    details = find_section(full, "Details")
    assert details is not None and page_range_for_span(full, details) == (2, 2)


def test_search_document_ranks_paragraphs_with_offsets():
    full = _synthetic_full_text()
    document = full.as_document()

    matches = search_document(full, "speedup", limit=3)
    assert matches and matches[0].page == 3
    assert "1.5x speedup" in matches[0].snippet
    assert "speedup" in document[matches[0].char_offset : matches[0].char_offset + 400]

    fused = search_document(full, "fused kernel", limit=3)
    assert {match.page for match in fused} == {2, 3}
    for match in fused:
        window = document[match.char_offset : match.char_offset + 400].lower()
        assert "fused kernel" in window

    phrase = search_document(full, "shared memory", limit=2)
    assert phrase and phrase[0].page == 2 and "Tiling uses shared memory." in phrase[0].snippet
    assert search_document(full, "nonexistentterm") == []
    assert search_document(full, "   ") == []


def test_pdf_store_roundtrip(tmp_path):
    store = FilesystemPdfStore(tmp_path / "pdfs")
    assert store.get("2401.12345") is None and not store.exists("2401.12345")
    store.put("2401.12345", b"%PDF-fake")
    assert store.exists("2401.12345") and store.get("2401.12345") == b"%PDF-fake"
    store.delete("2401.12345")
    assert store.get("2401.12345") is None
