"""Editable domain policy: keywords, query expansion, relevance scoring, ranking and related search.

Defaults come from the bundled policy.toml; an optional override file (Settings.policy_file) is
deep-merged over them, so a user can override one value without restating the rest.
"""

import hashlib
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from importlib import resources
from pathlib import Path
from typing import Any

_QUERY_SYNTAX = re.compile(r"\b(all|ti|abs|au|cat|id_list):")


def _table(data: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    value = data.get(key)
    if not isinstance(value, dict):
        raise ValueError(f"policy: missing [{key}] table")
    return value


def _strings(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError(f"{where} must be a list of strings")
    return tuple(value)


def _words(value: Any, where: str) -> tuple[str, ...]:
    if not isinstance(value, str):
        raise ValueError(f"{where} must be a whitespace-separated string")
    return tuple(value.split())


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{where} must be a number")
    return float(value)


def _whole(value: Any, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{where} must be an integer")
    return value


@dataclass(frozen=True, slots=True)
class QueryPolicy:
    """Turns a saved keyword into an arXiv query with phrase detection and synonym expansion."""

    default_keywords: tuple[str, ...]
    phrases: tuple[str, ...]
    expansions: Mapping[str, tuple[str, ...]]

    def to_arxiv_query(self, text: str) -> str:
        """'cuda moe' -> (ti:cuda OR abs:cuda) AND (ti:moe OR abs:moe OR ...variants).

        Raw arXiv syntax (ti:, cat:, ...) passes through unchanged. ti/abs are used instead of all:
        so author names and comment fields do not match.
        """
        if _QUERY_SYNTAX.search(text):
            return text
        text = text.lower()
        for phrase in self.phrases:
            text = re.sub(rf'(?<!")\b({phrase})\b(?!")', r'"\1"', text)
        groups = []
        for term in re.findall(r'"[^"]+"|\S+', text):
            key = re.sub(r"s\b", "", term) if term.startswith('"') else term
            variants = [term, *self.expansions.get(key, ())]
            alternatives = " OR ".join(
                f"{field}:{alt}" for alt in dict.fromkeys(variants) for field in ("ti", "abs")
            )
            groups.append(f"({alternatives})")
        return " AND ".join(groups)


@dataclass(frozen=True, slots=True)
class RelevanceTier:
    weight: int
    patterns: tuple[re.Pattern[str], ...]


@dataclass(frozen=True, slots=True)
class RelevancePolicy:
    """Domain relevance score: weighted regex tiers matched in title (x2) and abstract (x1)."""

    tiers: tuple[RelevanceTier, ...]
    system_categories: frozenset[str]
    system_category_bonus: int

    def score(self, title: str, summary: str, categories: Sequence[str]) -> int:
        total = 0
        for tier in self.tiers:
            for pattern in tier.patterns:
                total += tier.weight * (2 * bool(pattern.search(title)) + bool(pattern.search(summary)))
        if self.system_categories.intersection(categories):
            total += self.system_category_bonus
        return total

    @property
    def fingerprint(self) -> str:
        """Changes whenever scoring changes, so stored scores are refreshed only then."""
        blob = "|".join(f"{tier.weight}:{pattern.pattern}" for tier in self.tiers for pattern in tier.patterns)
        blob += "|" + ",".join(sorted(self.system_categories)) + f"|{self.system_category_bonus}"
        return hashlib.sha1(blob.encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class RankingPolicy:
    """Numbers behind the For-you feed. See the [ranking] comments in policy.toml."""

    half_life_days: float
    base_quality: float
    min_quality: float
    domain_weight: float
    domain_decay: float
    keyword_bonus: float
    keyword_bonus_cap: int
    taste_weight: float
    handled_sink: float
    taste_seen: float
    taste_saved: float
    taste_liked: float
    taste_disliked: float
    why_taste_threshold: float
    diversify_top: int
    diversity_penalty: float
    sketch_terms: int
    stopwords: frozenset[str]

    def with_half_life(self, days: float | None) -> "RankingPolicy":
        return self if days is None else replace(self, half_life_days=days)


@dataclass(frozen=True, slots=True)
class RelatedPolicy:
    stopwords: frozenset[str]


@dataclass(frozen=True, slots=True)
class Policy:
    queries: QueryPolicy
    relevance: RelevancePolicy
    ranking: RankingPolicy
    related: RelatedPolicy


def _deep_merge(base: Mapping[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        merged[key] = (
            _deep_merge(current, value) if isinstance(current, dict) and isinstance(value, dict) else value
        )
    return merged


def _parse(data: Mapping[str, Any]) -> Policy:
    keywords = _table(data, "keywords")
    queries = _table(data, "queries")
    relevance = _table(data, "relevance")
    ranking = _table(data, "ranking")
    related = _table(data, "related")

    expansions_data = queries.get("expansions", [])
    if not isinstance(expansions_data, list):
        raise ValueError("queries.expansions must be an array of tables")
    expansions: dict[str, tuple[str, ...]] = {}
    for index, item in enumerate(expansions_data):
        if not isinstance(item, dict) or not isinstance(item.get("term"), str):
            raise ValueError(f"queries.expansions[{index}] needs a string term")
        term = item["term"]
        if term in expansions:
            raise ValueError(f"duplicate query expansion for {term!r}")
        expansions[term] = _strings(item.get("variants"), f"queries.expansions[{index}].variants")

    tiers_data = relevance.get("tiers")
    if not isinstance(tiers_data, list) or not tiers_data:
        raise ValueError("relevance.tiers must be a non-empty array of tables")
    tiers: list[RelevanceTier] = []
    for index, item in enumerate(tiers_data):
        if not isinstance(item, dict):
            raise ValueError(f"relevance.tiers[{index}] must be a table")
        terms = item.get("terms")
        if not isinstance(terms, str):
            raise ValueError(f"relevance.tiers[{index}].terms must be a string")
        tiers.append(
            RelevanceTier(
                weight=_whole(item.get("weight"), f"relevance.tiers[{index}].weight"),
                patterns=tuple(re.compile(rf"\b{term}\b", re.I) for term in terms.split()),
            )
        )

    half_life = _number(ranking.get("half_life_days"), "ranking.half_life_days")
    domain_decay = _number(ranking.get("domain_decay"), "ranking.domain_decay")
    diversify_top = _whole(ranking.get("diversify_top"), "ranking.diversify_top")
    keyword_bonus_cap = _whole(ranking.get("keyword_bonus_cap"), "ranking.keyword_bonus_cap")
    sketch_terms = _whole(ranking.get("sketch_terms"), "ranking.sketch_terms")
    if half_life <= 0 or domain_decay <= 0:
        raise ValueError("ranking.half_life_days and ranking.domain_decay must be > 0")
    if diversify_top < 1 or sketch_terms < 1 or keyword_bonus_cap < 0:
        raise ValueError("ranking.diversify_top and sketch_terms must be >= 1, keyword_bonus_cap >= 0")

    return Policy(
        queries=QueryPolicy(
            default_keywords=_strings(keywords.get("defaults", []), "keywords.defaults"),
            phrases=_strings(queries.get("phrases", []), "queries.phrases"),
            expansions=expansions,
        ),
        relevance=RelevancePolicy(
            tiers=tuple(tiers),
            system_categories=frozenset(
                _strings(relevance.get("system_categories", []), "relevance.system_categories")
            ),
            system_category_bonus=_whole(
                relevance.get("system_category_bonus", 0), "relevance.system_category_bonus"
            ),
        ),
        ranking=RankingPolicy(
            half_life_days=half_life,
            base_quality=_number(ranking.get("base_quality"), "ranking.base_quality"),
            min_quality=_number(ranking.get("min_quality"), "ranking.min_quality"),
            domain_weight=_number(ranking.get("domain_weight"), "ranking.domain_weight"),
            domain_decay=domain_decay,
            keyword_bonus=_number(ranking.get("keyword_bonus"), "ranking.keyword_bonus"),
            keyword_bonus_cap=keyword_bonus_cap,
            taste_weight=_number(ranking.get("taste_weight"), "ranking.taste_weight"),
            handled_sink=_number(ranking.get("handled_sink"), "ranking.handled_sink"),
            taste_seen=_number(ranking.get("taste_seen"), "ranking.taste_seen"),
            taste_saved=_number(ranking.get("taste_saved"), "ranking.taste_saved"),
            taste_liked=_number(ranking.get("taste_liked"), "ranking.taste_liked"),
            taste_disliked=_number(ranking.get("taste_disliked"), "ranking.taste_disliked"),
            why_taste_threshold=_number(ranking.get("why_taste_threshold"), "ranking.why_taste_threshold"),
            diversify_top=diversify_top,
            diversity_penalty=_number(ranking.get("diversity_penalty"), "ranking.diversity_penalty"),
            sketch_terms=sketch_terms,
            stopwords=frozenset(_words(ranking.get("stopwords"), "ranking.stopwords")),
        ),
        related=RelatedPolicy(stopwords=frozenset(_words(related.get("stopwords"), "related.stopwords"))),
    )


def _bundled_defaults() -> dict[str, Any]:
    text = resources.files(__package__ or "paperfeed").joinpath("policy.toml").read_text(encoding="utf-8")
    return tomllib.loads(text)


def load_policy(path: Path | None = None, *, half_life_days: float | None = None) -> Policy:
    """Load the bundled policy, optionally deep-merged with a user override file.

    Raises ValueError naming the offending key when the file is malformed.
    """
    data: Mapping[str, Any] = _bundled_defaults()
    if path is not None:
        try:
            override = tomllib.loads(path.read_text(encoding="utf-8"))
        except OSError as error:
            raise ValueError(f"cannot read policy file {path}: {error}") from error
        except tomllib.TOMLDecodeError as error:
            raise ValueError(f"invalid TOML in {path}: {error}") from error
        data = _deep_merge(data, override)
    policy = _parse(data)
    if half_life_days is not None:
        policy = replace(policy, ranking=policy.ranking.with_half_life(half_life_days))
    return policy
