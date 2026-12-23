import base64
import json
import time

import pytest
from conftest import entry, make_settings, text_pdf
from fastapi.testclient import TestClient

from paperfeed.api import build_services, create_app

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}


@pytest.fixture
def mcp_env(tmp_path, fake_arxiv):
    settings = make_settings(tmp_path)
    services = build_services(settings, arxiv=fake_arxiv)
    app = create_app(settings, background=False, services=services)
    # The MCP transport rejects unknown Host headers; use an allowed localhost origin like a client.
    with TestClient(app, base_url="http://localhost:8787") as client:
        yield client, services, fake_arxiv


def _rpc(client, method, params=None):
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    response = client.post("/mcp", json=payload, headers=MCP_HEADERS)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def _list_tools(client):
    return {tool["name"]: tool for tool in _rpc(client, "tools/list")["tools"]}


def _call(client, name, arguments=None):
    """Call an MCP tool; returns (structured_result, error_text)."""
    result = _rpc(client, "tools/call", {"name": name, "arguments": arguments or {}})
    text = "\n".join(block.get("text", "") for block in result.get("content", []))
    if result.get("isError"):
        return None, text
    if "structuredContent" in result:
        return result["structuredContent"], None
    return json.loads(text), None


def _long_pdf() -> bytes:
    headings = ["1 Introduction", "2 Method", "2.1 Details"]
    pages = [
        "\n".join(
            [headings[page - 1]]
            + [f"Page {page} line {line:02d}: " + "kernel fusion gpu " * 4 for line in range(20)]
        )
        for page in (1, 2, 3)
    ]
    return text_pdf(pages, toc=[[1, "Introduction", 1], [2, "Method", 2], [2, "Details", 3]])


def test_tools_expose_described_input_and_output_schemas(mcp_env):
    client, _, _ = mcp_env
    initialize = {
        "protocolVersion": "2025-03-26",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "1"},
    }
    _rpc(client, "initialize", initialize)
    tools = _list_tools(client)

    expected = {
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
    assert expected <= set(tools)

    for name, tool in tools.items():
        assert tool["description"] and len(tool["description"]) > 30, name
        assert tool["inputSchema"]["type"] == "object", name
        for property_name, schema in tool["inputSchema"].get("properties", {}).items():
            assert schema.get("description"), f"{name}.{property_name} lacks a description"
        if name in expected and name != "get_page_image":  # image tool returns content blocks
            assert tool["outputSchema"]["type"] == "object", f"{name} has no output schema"

    read_paper = tools["read_paper"]
    assert read_paper["inputSchema"]["required"] == ["paper_id"]
    properties = read_paper["inputSchema"]["properties"]
    assert {"char_offset", "max_chars", "refresh", "page_start", "page_end", "section"} <= set(properties)
    assert properties["max_chars"]["maximum"] == 50000
    assert read_paper["annotations"]["readOnlyHint"] is False
    page_image = tools["get_page_image"]
    assert {"paper_id", "page", "dpi"} <= set(page_image["inputSchema"]["properties"])
    assert page_image["annotations"]["readOnlyHint"] is False

    assert tools["get_feed"]["annotations"]["readOnlyHint"] is True
    assert tools["remove_keyword"]["annotations"]["destructiveHint"] is True


def test_keyword_lifecycle_listing_and_feed(mcp_env):
    client, services, fake_arxiv = mcp_env
    fake_arxiv.entries = [
        entry(
            "2401.00001",
            title="Triton kernel fusion on GPUs",
            summary="cuda kernel optimization",
            published="2026-11-01T00:00:00Z",
        ),
        entry(
            "2401.00002",
            title="Triton kernel scheduling",
            summary="cuda kernel scheduling in triton",
            published="2026-11-02T00:00:00Z",
        ),
        entry(
            "2401.00003",
            title="Bowling action detection",
            summary="cricket video",
            published="2026-11-03T00:00:00Z",
        ),
    ]

    added, error = _call(client, "add_keyword", {"query": "  agent topic  "})
    assert error is None
    assert added["created"] is True and added["fetch_started"] is True
    assert added["keyword"]["query"] == "agent topic"
    keyword_id = added["keyword"]["id"]

    duplicate, error = _call(client, "add_keyword", {"query": "agent topic"})
    assert error is None and duplicate["created"] is False and duplicate["fetch_started"] is False
    assert duplicate["keyword"]["id"] == keyword_id

    deadline = time.monotonic() + 10
    page = None
    while time.monotonic() < deadline:
        page, error = _call(client, "list_papers", {"keyword": "agent topic", "limit": 1})
        assert error is None and page is not None
        if page["count"] == 1:
            break
        time.sleep(0.05)
    assert page is not None and page["count"] == 1
    assert page["papers"][0]["id"] == "2401.00002"  # newest first
    assert page["papers"][0]["abstract"] is None
    assert page["has_more"] is True and page["next_offset"] == 1

    second, error = _call(client, "list_papers", {"keyword": "agent topic", "limit": 1, "offset": 1})
    assert error is None and second is not None
    assert second["papers"][0]["id"] == "2401.00001" and second["has_more"] is False
    assert second["next_offset"] is None

    everything, error = _call(client, "list_papers", {"keyword": "agent topic", "include_off_topic": True})
    assert error is None and everything is not None
    assert {paper["id"] for paper in everything["papers"]} == {"2401.00001", "2401.00002", "2401.00003"}

    with_abstract, error = _call(
        client, "list_papers", {"keyword": "agent topic", "limit": 1, "include_abstract": True}
    )
    assert error is None and with_abstract is not None
    assert "cuda kernel scheduling" in with_abstract["papers"][0]["abstract"]

    _, error = _call(client, "list_papers", {"keyword": "no such keyword"})
    assert error is not None and "unknown keyword" in error

    keywords, error = _call(client, "list_keywords")
    assert error is None and keywords is not None
    seeded = next(item for item in keywords["keywords"] if item["query"] == "agent topic")
    assert seeded["on_topic_papers"] == 2 and seeded["total_papers"] == 3

    feed, error = _call(client, "get_feed", {"limit": 2})
    assert error is None and feed is not None
    assert feed["count"] >= 1
    assert feed["papers"][0]["rank"] is not None and feed["papers"][0]["why"]

    status, error = _call(client, "get_status")
    assert error is None and status is not None
    assert status["min_score"] == 10 and status["saved"] == 0 and not status["running"]

    fetch, error = _call(client, "trigger_fetch")
    assert error is None and fetch is not None and fetch["started"] is True
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and services.sync.status.running:
        time.sleep(0.05)

    removed, error = _call(client, "remove_keyword", {"keyword_id": keyword_id})
    assert error is None and removed == {"keyword_id": keyword_id, "removed": True}
    removed_again, _ = _call(client, "remove_keyword", {"keyword_id": keyword_id})
    assert removed_again == {"keyword_id": keyword_id, "removed": False}


def test_read_paper_streams_chunks_from_cached_full_text(mcp_env):
    client, _, fake_arxiv = mcp_env
    fake_arxiv.pdf = _long_pdf()

    chunk, error = _call(client, "read_paper", {"paper_id": "2401.55555"})
    assert error is None and chunk is not None
    assert chunk["page_count"] == 3
    assert chunk["first_page"] == 1 and chunk["last_page"] == 3
    assert "=== Page 1 ===" in chunk["text"] and "=== Page 3 ===" in chunk["text"]
    assert chunk["truncated"] is False and chunk["next_char_offset"] is None
    assert chunk["from_cache"] is False
    full_text = chunk["text"]
    assert chunk["total_chars"] == len(full_text)

    cached, error = _call(client, "read_paper", {"paper_id": "2401.55555"})
    assert error is None and cached is not None and cached["from_cache"] is True

    pieces: list[str] = []
    offset = 0
    for _ in range(20):
        piece, error = _call(
            client, "read_paper", {"paper_id": "2401.55555", "char_offset": offset, "max_chars": 1000}
        )
        assert error is None and piece is not None
        pieces.append(piece["text"])
        assert piece["truncated"] == (piece["next_char_offset"] is not None)
        if piece["next_char_offset"] is None:
            break
        assert piece["next_char_offset"] == offset + len(piece["text"])
        offset = piece["next_char_offset"]
    assert "".join(pieces) == full_text

    _, error = _call(client, "read_paper", {"paper_id": "../etc/passwd"})
    assert error is not None and "bad arXiv id" in error

    # page range selection and outline navigation
    partial, error = _call(client, "read_paper", {"paper_id": "2401.55555", "page_start": 2, "page_end": 3})
    assert error is None and partial is not None
    assert partial["first_page"] == 2 and partial["last_page"] == 3
    assert "=== Page 1 ===" not in partial["text"]
    assert "=== Page 2 ===" in partial["text"] and "=== Page 3 ===" in partial["text"]

    _, error = _call(client, "read_paper", {"paper_id": "2401.55555", "page_start": 3, "page_end": 2})
    assert error is not None

    outline, error = _call(client, "get_paper_outline", {"paper_id": "2401.55555"})
    assert error is None and outline is not None
    assert outline["has_outline"] is True and outline["page_count"] == 3
    assert [(s["level"], s["title"], s["page"]) for s in outline["sections"]] == [
        (1, "Introduction", 1),
        (2, "Method", 2),
        (2, "Details", 3),
    ]
    sections = outline["sections"]
    assert all(section["chars"] > 0 for section in sections)
    assert sections[0]["char_start"] < sections[1]["char_start"] < sections[2]["char_start"]

    # read only a named section; bounds and section field are reported
    method, error = _call(client, "read_paper", {"paper_id": "2401.55555", "section": "Method"})
    assert error is None and method is not None
    assert method["section"] == "Method"
    assert method["first_page"] == 2 and method["last_page"] == 2
    assert "2 Method" in method["text"] and "1 Introduction" not in method["text"]
    assert "Page 3 line" not in method["text"]

    details, error = _call(client, "read_paper", {"paper_id": "2401.55555", "section": "Details"})
    assert error is None and details is not None
    assert details["section"] == "Details" and details["first_page"] == 3

    _, error = _call(
        client,
        "read_paper",
        {"paper_id": "2401.55555", "section": "Method", "page_start": 1},
    )
    assert error is not None
    _, error = _call(client, "read_paper", {"paper_id": "2401.55555", "section": "Nope"})
    assert error is not None and "available sections" in error

    # in-paper search returns a paragraph offset that read_paper can continue from
    found, error = _call(client, "search_paper", {"paper_id": "2401.55555", "query": "Page 3 line 05", "limit": 3})
    assert error is None and found is not None
    assert found["matches"] and found["matches"][0]["page"] == 3
    match = found["matches"][0]
    assert "line 05" in match["snippet"]
    excerpt, error = _call(client, "read_paper", {"paper_id": "2401.55555", "char_offset": match["char_offset"]})
    assert error is None and excerpt is not None and "line 05" in excerpt["text"]

    fake_arxiv.pdf = b""
    _, error = _call(client, "read_paper", {"paper_id": "2401.66666"})
    assert error is not None and "no pdf" in error


def test_get_page_image_returns_image_content(mcp_env):
    client, _, fake_arxiv = mcp_env
    fake_arxiv.pdf = _long_pdf()

    result = _rpc(
        client,
        "tools/call",
        {
            "name": "get_page_image",
            "arguments": {"paper_id": "2401.55555", "page": 2, "dpi": 90},
        },
    )
    assert not result.get("isError")
    assert [block["type"] for block in result["content"]] == ["image", "text"]
    image_block = result["content"][0]
    assert image_block["mimeType"] in ("image/webp", "image/png")
    assert len(base64.b64decode(image_block["data"])) > 500
    assert "page 2/3" in result["content"][1]["text"]

    bad_page = _rpc(
        client,
        "tools/call",
        {"name": "get_page_image", "arguments": {"paper_id": "2401.55555", "page": 99}},
    )
    assert bad_page.get("isError") is True


def test_get_paper_and_update_paper_state(mcp_env):
    client, _, fake_arxiv = mcp_env
    fake_arxiv.catalog["2401.77777"] = entry(
        "2401.77777",
        title="Triton kernel fusion on GPUs",
        summary="cuda kernel optimization in a tensor compiler",
        authors=("Ada Lovelace", "Alan Turing"),
    )

    detail, error = _call(client, "get_paper", {"paper_id": "2401.77777"})
    assert error is None and detail is not None
    assert detail["in_library"] is False and detail["full_text_cached"] is False
    assert detail["abs_url"] == "https://arxiv.org/abs/2401.77777"
    assert "cuda kernel optimization" in detail["abstract"]
    assert detail["state"]["saved"] is False and detail["state"]["vote"] == 0

    voted, error = _call(client, "update_paper", {"paper_id": "2401.77777", "vote": 1})
    assert error is None and voted is not None
    assert voted["in_library"] is True and voted["state"]["vote"] == 1

    annotated, error = _call(client, "update_paper", {"paper_id": "2401.77777", "note": "read section 3"})
    assert error is None and annotated is not None
    assert annotated["state"]["saved"] is True and annotated["state"]["note"] == "read section 3"
    assert annotated["state"]["vote"] == 1

    read, error = _call(client, "update_paper", {"paper_id": "2401.77777", "read": True})
    assert error is None and read is not None and read["state"]["read"] is True

    stored, error = _call(client, "get_paper", {"paper_id": "2401.77777"})
    assert error is None and stored is not None and stored["in_library"] is True
    assert stored["state"]["note"] == "read section 3"

    _, error = _call(client, "update_paper", {"paper_id": "2401.77777", "saved": False, "note": "x"})
    assert error is not None and "saved" in error

    _, error = _call(client, "update_paper", {"paper_id": "2401.77777"})
    assert error is not None and "at least one" in error

    _, error = _call(client, "update_paper", {"paper_id": "2401.77777", "vote": 5})
    assert error is not None

    _, error = _call(client, "get_paper", {"paper_id": "2401.99999"})
    assert error is not None and "was not found" in error


def test_search_arxiv_and_related_papers(mcp_env):
    client, _, fake_arxiv = mcp_env
    fake_arxiv.entries = [
        entry("2401.11111", title="GPU kernel tuning", summary="cuda kernel optimization"),
        entry("2401.22222", title="Second GPU paper", summary="triton kernel compiler"),
    ]
    results, error = _call(client, "search_arxiv", {"query": "cuda moe", "limit": 5})
    assert error is None and results is not None
    assert results["count"] == 2
    assert results["papers"][0]["abstract"] is not None
    assert fake_arxiv.search_calls[-1]["max_results"] == 6
    assert str(fake_arxiv.search_calls[-1]["query"]).startswith("(ti:cuda")

    _, error = _call(client, "search_arxiv", {"query": "   "})
    assert error is not None

    fake_arxiv.recommended = [entry("2401.55555", title="Recommended GPU paper")]
    related, error = _call(client, "related_papers", {"paper_id": "2401.12345", "limit": 5})
    assert error is None and related is not None
    assert [paper["id"] for paper in related["papers"]] == ["2401.55555"]

    fake_arxiv.catalog["2401.12345"] = entry("2401.12345", title="Triton kernel fusion")
    saved, error = _call(client, "update_paper", {"paper_id": "2401.12345", "saved": True})
    assert error is None and saved is not None

    fake_arxiv.recommended = []
    fake_arxiv.fail_recommendations = True
    fake_arxiv.entries = [
        entry("2401.66666", title="Kernel scheduling"),
        entry("2401.12345", title="Self"),
    ]
    fallback, error = _call(client, "related_papers", {"paper_id": "2401.12345", "limit": 5})
    assert error is None and fallback is not None
    assert [paper["id"] for paper in fallback["papers"]] == ["2401.66666"]
