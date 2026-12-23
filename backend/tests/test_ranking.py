from datetime import UTC, datetime

import pytest

from paperfeed.library import bibtex
from paperfeed.models import Paper, RankedPaper
from paperfeed.policy import load_policy
from paperfeed.ranking import Ranker

POLICY = load_policy()
NOW = datetime(2026, 11, 3, tzinfo=UTC)


@pytest.fixture
def ranker():
    return Ranker(POLICY.ranking)


def _paper(
    paper_id="1",
    title="MoE kernel A",
    summary="",
    published="2026-11-01T00:00:00Z",
    score=20,
    keywords=("a",),
    authors=("Ada Lovelace",),
    categories=(),
):
    return Paper(
        id=paper_id,
        title=title,
        summary=summary,
        authors=authors,
        published=published,
        categories=categories,
        score=score,
        keywords=tuple(keywords),
    )


def test_freshness_overlap_and_taste(ranker):
    moe = "mixture of experts routing gpu kernel expert parallel all-to-all"
    papers = [
        _paper("1", "MoE kernel A", moe),
        _paper("2", "MoE kernel B", moe),
        _paper("3", "Old paper", "attention", published="2026-09-01T00:00:00Z"),
        _paper("4", "Multi keyword", "attention", keywords=("a", "b", "c")),
        _paper("5", "Quantization of LLM weights", "int4 quantization of weights for llm inference"),
        _paper("6", "Quantization study", "int4 quantization calibration for llm inference"),
    ]
    ranked = ranker.rank(papers, votes={}, now=NOW)
    ids = [item.paper.id for item in ranked]
    assert ids.index("4") < ids.index("3")  # overlap + freshness beat an old single-keyword paper
    assert ids[-1] == "3"  # 2 months old -> bottom

    ranked = ranker.rank(papers, votes={"1": 1, "5": -1}, now=NOW)
    ids = [item.paper.id for item in ranked]
    assert ids.index("2") < ids.index("6")  # liking one MoE paper lifts the other above quantization
    why = next(item.why for item in ranked if item.paper.id == "2")
    assert "like “MoE kernel A”" in why


def test_strong_older_paper_beats_weak_new_one(ranker):
    now = datetime(2026, 11, 22, tzinfo=UTC)
    strong = _paper(
        "s", "MoE dispatch warp specialization", "expert parallel", published="2026-11-12T00:00:00Z", score=67
    )
    weak = _paper("w", "Molecule alignment", "gpu speed", published="2026-11-18T00:00:00Z", score=12)
    assert [item.paper.id for item in ranker.rank([strong, weak], votes={}, now=now)] == ["s", "w"]


def test_saved_and_seen_shape_taste_and_sink(ranker):
    moe = "mixture of experts routing gpu kernel expert parallel all-to-all"
    quant = "int4 quantization calibration for llm inference"
    papers = [
        _paper("1", "MoE kernel A", moe),
        _paper("2", "MoE kernel B", moe),
        _paper("5", "Quantization A", quant),
        _paper("6", "Quantization B", quant),
    ]
    ranked = ranker.rank(papers, votes={}, now=NOW, saved=frozenset({"1"}), seen=frozenset({"5"}))
    ids = [item.paper.id for item in ranked]
    assert ids.index("2") < ids.index("6")  # saving acts like a thumbs-up
    assert set(ids[-2:]) == {"1", "5"}  # already-touched papers sink


def test_diversify_spreads_near_duplicates(ranker):
    duplicate = "kv cache compression eviction for long context llm serving"
    other = "warp specialized gemm kernel on hopper tensor cores"
    filler = [
        _paper(f"f{index}", f"filler {index}", f"unrelated topic number {index} graph") for index in range(4)
    ]
    papers = [
        _paper("a", "KV cache A", duplicate),
        _paper("b", "KV cache B", duplicate),
        _paper("c", "GEMM kernel", other),
        *filler,
    ]
    vectors = ranker.tfidf_vectors(papers)
    ranks = [3.0, 2.9, 2.0, 0.1, 0.1, 0.1, 0.1]
    assert len(ranks) == len(papers)
    ranked = [RankedPaper(paper=paper, rank=rank, why=()) for paper, rank in zip(papers, ranks, strict=True)]
    order = [item.paper.id for item in ranker.diversify(ranked, vectors)]
    assert order[:2] == ["a", "c"]


def test_vectors_are_reused_until_the_paper_set_changes(ranker):
    papers = [_paper("1", "MoE kernel A", "expert parallel"), _paper("2", "Quantization", "int4 weights")]
    first = ranker.cached_vectors(papers)
    assert ranker.cached_vectors(papers) is first
    grown = [*papers, _paper("3", "New paper", "flash attention kernel")]
    second = ranker.cached_vectors(grown)
    assert second is not first
    assert "3" in second


def test_diversify_matches_exhaustive_reference(ranker):
    from paperfeed.ranking import _sketch

    texts = [
        ("a", "kv cache compression eviction long context llm serving", 3.0),
        ("b", "kv cache compression eviction long context llm serving", 2.9),
        ("c", "warp specialized gemm kernel hopper tensor cores", 2.0),
        ("d", "kv cache compression eviction long context llm serving", 1.8),
        ("e", "triton kernel fusion gpu compiler", 1.5),
        ("f", "unrelated graph topic number one", 0.8),
        ("g", "unrelated graph topic number two", 0.7),
        ("h", "unrelated graph topic number three", 0.6),
    ]
    papers = [_paper(paper_id, f"title {paper_id}", summary) for paper_id, summary, _ in texts]
    vectors = ranker.tfidf_vectors(papers)
    ranked = [
        RankedPaper(paper=paper, rank=rank, why=()) for paper, (_, _, rank) in zip(papers, texts, strict=True)
    ]

    # exhaustive MMR reference: dot every picked paper against every remaining paper
    policy = POLICY.ranking
    sketches = {item.paper.id: _sketch(vectors[item.paper.id], policy.sketch_terms) for item in ranked}
    head = list(ranked)
    nearest = {item.paper.id: 0.0 for item in head}
    expected: list[str] = []
    while head:
        best = max(
            head,
            key=lambda item: item.rank * (1 - policy.diversity_penalty * nearest[item.paper.id]),
        )
        head.remove(best)
        expected.append(best.paper.id)
        for item in head:
            similarity = sum(
                weight * sketches[item.paper.id].get(term, 0.0) for term, weight in sketches[best.paper.id].items()
            )
            nearest[item.paper.id] = max(nearest[item.paper.id], similarity)

    assert [item.paper.id for item in ranker.diversify(ranked, vectors)] == expected


def test_bibtex_entry():
    paper = _paper(
        "2611.12345",
        "Fast & Furious MoE",
        authors=("Ada Lovelace", "Alan Turing"),
        published="2026-11-01T00:00:00Z",
        categories=("cs.DC",),
    )
    entry = bibtex(paper)
    assert entry.startswith("@misc{lovelace2026fast,")
    assert "Fast \\& Furious" in entry
    assert "Ada Lovelace and Alan Turing" in entry
