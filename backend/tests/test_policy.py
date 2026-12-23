import pytest

from paperfeed.arxiv import check_arxiv_id
from paperfeed.errors import InvalidArxivId
from paperfeed.policy import load_policy


@pytest.fixture(scope="module")
def policy():
    return load_policy()


def test_query_expansion(policy):
    queries = policy.queries
    assert queries.to_arxiv_query("ti:triton") == "ti:triton"
    q = queries.to_arxiv_query("cuda moe")
    assert q.startswith("(ti:cuda OR abs:cuda) AND (")
    assert 'abs:"mixture of experts"' in q and "all:" not in q
    assert 'ti:"flash attention"' in queries.to_arxiv_query("flash attention")
    assert "abs:megakernel" in queries.to_arxiv_query("mega kernel")
    assert 'ti:"ai compilers"' in queries.to_arxiv_query("deep learning compiler")


def test_arxiv_ids():
    check_arxiv_id("2401.12345")
    check_arxiv_id("hep-th/9901001")
    for bad in ("../etc/passwd", "2401.12345v2"):
        with pytest.raises(InvalidArxivId):
            check_arxiv_id(bad)


def test_relevance_separates_on_and_off_topic(policy):
    on = policy.relevance.score(
        "Neptune: ML Operator Fusion for Locality and Parallelism on GPUs",
        "We fuse kernels in a tensor compiler and generate Triton code, 1.5x speedup on H100.",
        ("cs.LG",),
    )
    off = policy.relevance.score(
        "Deep Learning Based Illegal Bowling Action Detection",
        "A CNN classifies cricket bowling videos with high accuracy.",
        ("cs.CV",),
    )
    assert on >= 10 > off


def test_defaults(policy):
    assert policy.queries.default_keywords[0] == "cuda moe"
    assert policy.ranking.half_life_days == 7.0
    assert policy.ranking.diversity_penalty == 0.5


def test_override_file_merges_with_defaults(tmp_path):
    override = tmp_path / "policy.toml"
    override.write_text("[ranking]\nhalf_life_days = 10\n", encoding="utf-8")
    policy = load_policy(override)
    assert policy.ranking.half_life_days == 10
    assert policy.ranking.diversity_penalty == 0.5  # untouched defaults survive
    assert policy.ranking.stopwords  # and so do list-valued defaults

    assert load_policy(override, half_life_days=3.0).ranking.half_life_days == 3.0


def test_malformed_override_names_the_problem(tmp_path):
    override = tmp_path / "policy.toml"
    override.write_text("[ranking]\nhalf_life_days = 'soon'\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ranking.half_life_days"):
        load_policy(override)
    override.write_text("[ranking]\nhalf_life_days = 0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="half_life_days"):
        load_policy(override)
    with pytest.raises(ValueError, match="cannot read policy file"):
        load_policy(tmp_path / "missing.toml")
