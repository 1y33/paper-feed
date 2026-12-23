import time

import pytest
from conftest import entry, make_settings, sample_pdf
from fastapi.testclient import TestClient

from paperfeed.api import build_services, create_app
from paperfeed.models import FetchedPaper


@pytest.fixture
def api(tmp_path, fake_arxiv):
    settings = make_settings(tmp_path)
    services = build_services(settings, arxiv=fake_arxiv)
    app = create_app(settings, background=False, services=services)
    with TestClient(app) as client:
        yield client, services, fake_arxiv


def _vote(client, paper_id="2401.12345", vote=1, **overrides):
    paper = {
        "title": "Triton kernel fusion on GPUs",
        "summary": "cuda kernel triton optimization for inference serving",
        "authors": ["Ada Lovelace"],
        "published": "2026-11-01T00:00:00Z",
        "categories": ["cs.DC"],
    }
    paper.update(overrides)
    return client.post(f"/api/papers/{paper_id}/vote", json={"vote": vote, "paper": paper})


def test_health_and_status_shape(api):
    client, _, _ = api
    assert client.get("/api/health").json() == {"ok": True}
    status = client.get("/api/status").json()
    assert status == {
        "running": False,
        "last_run": None,
        "last_new": 0,
        "error": None,
        "backfill": None,
        "backfill_new": 0,
        "min_score": 10,
        "backfill_since": 0,
        "backfill_progress": "0/0 windows",
        "saved": 0,
        "unread": 0,
    }


def test_keyword_lifecycle(api):
    client, _, _ = api
    assert client.post("/api/keywords", json={"query": "   "}).status_code == 400
    too_long = client.post("/api/keywords", json={"query": "x" * 201})
    assert too_long.status_code == 400
    assert isinstance(too_long.json()["detail"], str)

    seeded = client.get("/api/keywords").json()
    assert len(seeded) == 7  # defaults come from policy.toml on a fresh database
    assert [item["query"] for item in seeded] == sorted(item["query"] for item in seeded)

    created = client.post("/api/keywords", json={"query": "  my keyword  "})
    assert created.status_code == 200
    assert created.json()["query"] == "my keyword"
    keyword_id = created.json()["id"]
    listed = client.get("/api/keywords").json()
    assert {"id": keyword_id, "query": "my keyword", "total": 0, "count": 0} in listed

    duplicate = client.post("/api/keywords", json={"query": "my keyword"})
    assert duplicate.json()["id"] == keyword_id

    assert client.delete(f"/api/keywords/{keyword_id}").json() == {"ok": True}
    assert keyword_id not in [item["id"] for item in client.get("/api/keywords").json()]
    assert client.delete("/api/keywords/9999").status_code == 200


def test_vote_save_note_bibtex_and_feed(api):
    client, _, _ = api
    assert _vote(client).status_code == 200

    feed = client.get("/api/feed", params={"limit": 10}).json()
    assert [item["id"] for item in feed] == ["2401.12345"]
    paper = feed[0]
    assert paper["vote"] == 1 and paper["saved"] is False
    assert paper["score"] >= 10 and paper["rank"] > 0 and paper["why"]

    assert client.post("/api/papers/2401.12345/save", json={"saved": True}).json() == {"ok": True}
    saved = client.get("/api/saved").json()
    assert [item["id"] for item in saved] == ["2401.12345"]
    assert saved[0]["saved"] is True and saved[0]["saved_at"] is not None

    patched = client.patch("/api/saved/2401.12345", json={"read": True, "note": "read section 3"})
    assert patched.status_code == 200 and patched.json() == {"ok": True}
    assert [item["id"] for item in client.get("/api/saved", params={"read": "true"}).json()] == ["2401.12345"]
    assert client.get("/api/saved", params={"read": "false"}).json() == []
    assert client.get("/api/saved").json()[0]["note"] == "read section 3"

    bib = client.get("/api/saved/export.bib")
    assert bib.status_code == 200
    assert bib.text.startswith("@misc{lovelace2026triton,")
    assert "attachment" in bib.headers["content-disposition"]

    assert client.post("/api/papers/2401.12345/seen").json() == {"ok": True}
    assert client.get("/api/feed", params={"limit": 10}).json()[0]["seen"] is True

    # failures map to 400 with a string detail the frontend can show
    too_long_note = client.patch("/api/saved/2401.12345", json={"note": "x" * 5001})
    assert too_long_note.status_code == 400
    assert isinstance(too_long_note.json()["detail"], str)
    for response in (
        client.post("/api/papers/2401.12345/vote", json={"vote": 2}),
        client.post("/api/papers/not-an-id/vote", json={"vote": 1}),
        client.post("/api/papers/not-an-id/save", json={"saved": True}),
        client.post("/api/papers/not-an-id/seen"),
        client.get("/api/papers/not-an-id/thumb"),
    ):
        assert response.status_code == 400
        assert isinstance(response.json()["detail"], str)


def test_papers_listing_filters_and_ordering(api):
    client, services, fake_arxiv = api
    fake_arxiv.entries = [
        entry(
            "2401.11111",
            title="GPU kernel tuning",
            summary="cuda kernel optimization",
            published="2026-10-01T00:00:00Z",
        ),
        entry(
            "2401.22222",
            title="Second GPU paper",
            summary="triton kernel compiler",
            published="2026-11-01T00:00:00Z",
        ),
    ]
    keyword_id = client.post("/api/keywords", json={"query": "cuda moe"}).json()["id"]
    services.database.save_papers(
        [
            FetchedPaper(
                entry=entry(
                    "2401.33333",
                    title="Bowling action detection",
                    summary="cricket video",
                    published="2026-12-01T00:00:00Z",
                ),
                score=0,
            )
        ],
        keyword_id,
    )

    latest = client.get("/api/papers", params={"limit": 10}).json()
    assert [item["id"] for item in latest] == ["2401.22222", "2401.11111"]  # newest first, off-topic hidden
    everything = client.get("/api/papers", params={"limit": 10, "all": True}).json()
    assert [item["id"] for item in everything] == ["2401.33333", "2401.22222", "2401.11111"]
    filtered = client.get("/api/papers", params={"q": "triton"}).json()
    assert [item["id"] for item in filtered] == ["2401.22222"]
    by_keyword = client.get("/api/papers", params={"keyword_id": keyword_id, "limit": 1000}).json()
    assert len(by_keyword) == 2  # limit clamps to 200 instead of failing


def test_live_search_and_error_mapping(api):
    client, _, fake_arxiv = api
    fake_arxiv.entries = [
        entry("2401.11111", title="GPU kernel tuning", summary="cuda kernel optimization"),
        entry("2401.22222", title="Second GPU paper", summary="triton kernel compiler"),
    ]
    results = client.get("/api/search", params={"q": "cuda moe"}).json()
    assert [item["id"] for item in results] == ["2401.11111", "2401.22222"]
    assert results[0]["score"] >= 10
    assert fake_arxiv.search_calls[0]["max_results"] == 50
    assert client.get("/api/search", params={"q": "   "}).json() == []

    fake_arxiv.fail_search = True
    failure = client.get("/api/search", params={"q": "cuda"})
    assert failure.status_code == 502
    assert "arXiv error" in failure.json()["detail"]


def test_related_recommendations_with_title_fallback(api):
    client, _, fake_arxiv = api
    fake_arxiv.recommended = [entry("2401.55555", title="Recommended GPU paper")]
    recommendations = client.get("/api/papers/2401.12345/related", params={"title": "Some title"}).json()
    assert [item["id"] for item in recommendations] == ["2401.55555"]

    fake_arxiv.recommended = []
    fake_arxiv.fail_recommendations = True
    fake_arxiv.entries = [
        entry("2401.66666", title="Kernel scheduling"),
        entry("2401.12345", title="Self"),
    ]
    fallback = client.get("/api/papers/2401.12345/related", params={"title": "Triton kernel fusion"}).json()
    assert [item["id"] for item in fallback] == ["2401.66666"]
    assert fake_arxiv.search_calls[-1]["sort"] == "relevance"
    assert fake_arxiv.search_calls[-1]["query"].startswith("ti:Triton OR ti:kernel")

    fake_arxiv.entries = []
    assert client.get("/api/papers/2401.12345/related", params={"title": ""}).json() == []


def test_thumbnail_is_queued_then_served(api):
    client, _, fake_arxiv = api
    fake_arxiv.pdf = sample_pdf()
    first = client.get("/api/papers/2401.12345/thumb")
    assert first.status_code == 404
    assert first.headers["retry-after"] == "2"

    deadline = time.monotonic() + 20
    response = None
    while time.monotonic() < deadline:
        response = client.get("/api/papers/2401.12345/thumb")
        if response.status_code == 200:
            break
        time.sleep(0.05)
    assert response is not None and response.status_code == 200
    assert response.headers["content-type"].startswith("image/")
    assert response.headers["cache-control"].startswith("public, max-age=31536000")
    assert len(response.content) > 500


def test_static_assets_are_cached_immutably(tmp_path, fake_arxiv):
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "assets" / "app.js").write_text("console.log('hi')", encoding="utf-8")
    (static / "index.html").write_text("<html></html>", encoding="utf-8")
    settings = make_settings(tmp_path, STATIC_DIR=str(static))
    services = build_services(settings, arxiv=fake_arxiv)
    app = create_app(settings, background=False, services=services)
    with TestClient(app) as client:
        asset = client.get("/assets/app.js")
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == "public, max-age=31536000, immutable"
        index = client.get("/")
        assert index.status_code == 200
        assert index.headers["cache-control"] == "no-cache"


def test_json_responses_are_gzipped_but_images_are_not(api):
    client, services, fake_arxiv = api
    keyword_id = services.database.add_keyword("cuda moe")
    services.database.save_papers(
        [FetchedPaper(entry=entry("2401.77777", summary="x " * 400), score=20)], keyword_id
    )
    response = client.get("/api/papers", params={"limit": 10}, headers={"Accept-Encoding": "gzip"})
    assert response.status_code == 200
    assert response.headers.get("content-encoding") == "gzip"
    assert response.json()[0]["id"] == "2401.77777"

    fake_arxiv.pdf = sample_pdf()
    client.get("/api/papers/2401.77777/thumb")
    deadline = time.monotonic() + 20
    image = None
    while time.monotonic() < deadline:
        image = client.get("/api/papers/2401.77777/thumb", headers={"Accept-Encoding": "gzip"})
        if image.status_code == 200:
            break
        time.sleep(0.05)
    assert image is not None and image.status_code == 200
    assert image.headers.get("content-encoding") is None
