from datetime import UTC, datetime

from conftest import entry, make_settings

from paperfeed.database import Database
from paperfeed.policy import load_policy
from paperfeed.sync import SyncService, backfill_windows


class RecordingThumbs:
    """Stands in for ThumbnailService: records which papers were queued for rendering."""

    def __init__(self) -> None:
        self.ids: list[str] = []

    def ensure_many(self, paper_ids) -> None:
        self.ids.extend(paper_ids)


def _service(settings, fake_arxiv):
    policy = load_policy()
    database = Database(settings.db_path)
    database.initialize(relevance=policy.relevance, default_keywords=())
    thumbs = RecordingThumbs()
    service = SyncService(database=database, arxiv=fake_arxiv, policy=policy, settings=settings, thumbs=thumbs)
    return service, database, thumbs


def test_backfill_windows_newest_first_without_current_quarter():
    windows = backfill_windows(2024, datetime(2025, 5, 1, tzinfo=UTC))
    assert [window.label for window in windows] == [
        "2025-Q1",
        "2024-Q4",
        "2024-Q3",
        "2024-Q2",
        "2024-Q1",
    ]
    assert (windows[0].start, windows[0].end) == ("202501010000", "202503312359")
    assert (windows[1].start, windows[1].end) == ("202410010000", "202412312359")


def test_fetch_saves_papers_and_queues_only_on_topic_thumbnails(settings, fake_arxiv):
    service, database, thumbs = _service(settings, fake_arxiv)
    keyword_id = database.add_keyword("cuda moe")
    fake_arxiv.entries = [
        entry("2401.00001", title="Triton kernel fusion on GPUs", summary="cuda kernel optimization"),
        entry("2401.00002", title="Quantum chemistry of molecules", summary="an unrelated abstract"),
    ]
    service.fetch_all()

    status = service.status
    assert status.running is False
    assert status.error is None
    assert status.last_new == 2
    assert status.last_run is not None
    papers = database.list_papers(
        keyword_id=None,
        query="",
        limit=10,
        offset=0,
        include_off_topic=True,
        min_score=settings.min_score,
    )
    assert {paper.id for paper in papers} == {"2401.00001", "2401.00002"}
    assert thumbs.ids == ["2401.00001"]
    assert fake_arxiv.search_calls[0]["max_results"] == settings.max_per_keyword
    assert fake_arxiv.search_calls[0]["query"].startswith("(ti:cuda OR abs:cuda)")

    # A second fetch inserts nothing new and reports last_new == 0.
    service.fetch_all([keyword_id])
    assert service.status.last_new == 0


def test_failing_keyword_does_not_stop_the_others(tmp_path, fake_arxiv):
    settings = make_settings(tmp_path)
    service, database, _ = _service(settings, fake_arxiv)
    database.add_keyword("broken")
    database.add_keyword("cuda moe")
    fake_arxiv.fail_search_on = {"broken"}
    fake_arxiv.entries = [entry()]

    service.fetch_all()

    assert service.status.error is not None and "broken" in service.status.error
    assert service.status.last_new == 1
    assert service.status.running is False


def test_backfill_records_windows_and_resumes(tmp_path, fake_arxiv):
    settings = make_settings(tmp_path, BACKFILL_SINCE="2025")
    service, database, thumbs = _service(settings, fake_arxiv)
    keyword_id = database.add_keyword("cuda moe")
    fake_arxiv.entries = [entry("2401.00001")]

    new = service.backfill_keyword(keyword_id, "cuda moe")
    expected_labels = {window.label for window in backfill_windows(2025)}
    assert len(expected_labels) >= 4
    assert new == 1  # the fake returns the same paper for every window; only the first insert is new
    assert database.backfill_windows_done(keyword_id) == expected_labels
    assert len(fake_arxiv.search_calls) == len(expected_labels)
    assert thumbs.ids == ["2401.00001"]

    searches_so_far = len(fake_arxiv.search_calls)
    assert service.backfill_keyword(keyword_id, "cuda moe") == 0
    assert len(fake_arxiv.search_calls) == searches_so_far  # finished windows are skipped


def test_backfill_is_disabled_when_since_is_zero(settings, fake_arxiv):
    service, database, _ = _service(settings, fake_arxiv)
    database.add_keyword("cuda moe")
    service.backfill_all()
    assert fake_arxiv.search_calls == []
