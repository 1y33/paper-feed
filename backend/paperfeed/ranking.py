"""For-you feed ranking: tf-idf taste profile, freshness decay, keyword overlap and MMR diversity."""

import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime

from .models import Rankable, RankedPaper
from .policy import RankingPolicy


def _dot(left: Mapping[str, float], right: Mapping[str, float]) -> float:
    if len(left) > len(right):
        left, right = right, left
    total, get = 0.0, right.get
    for term, weight in left.items():  # innermost op of ranking and MMR: a plain loop beats sum()
        other = get(term)
        if other:
            total += weight * other
    return total


def age_days(published: str, now: datetime) -> float:
    try:
        moment = datetime.fromisoformat(published.replace("Z", "+00:00"))
    except ValueError:
        return 365.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0.0, (now - moment).total_seconds() / 86400)


def _sketch(vector: Mapping[str, float], terms: int) -> dict[str, float]:
    top = dict(sorted(vector.items(), key=lambda item: -item[1])[:terms])
    norm = math.sqrt(sum(value * value for value in top.values())) or 1
    return {term: value / norm for term, value in top.items()}


class Ranker:
    """Ranks candidate papers for the For-you feed and owns the token/vector caches it reuses."""

    def __init__(self, policy: RankingPolicy):
        self._policy = policy
        self._word = re.compile(r"[a-z][a-z0-9\-]+")
        self._token_cache: dict[str, Counter[str]] = {}
        self._vector_ids: frozenset[str] = frozenset()
        self._vectors: dict[str, dict[str, float]] = {}

    def tokens(self, text: str) -> list[str]:
        words = [
            word
            for word in self._word.findall(text.lower())
            if len(word) > 2 and word not in self._policy.stopwords
        ]
        return words + [f"{first} {second}" for first, second in zip(words, words[1:], strict=False)]

    def paper_tokens(self, paper: Rankable) -> Counter[str]:
        """Token counts with the title counted twice, cached per paper so only new text is tokenized."""
        cached = self._token_cache.get(paper.id)
        if cached is None:
            if len(self._token_cache) > 8000:  # bounded; a personal library stays far below this
                self._token_cache.clear()
            cached = Counter(self.tokens(paper.title + " " + paper.title + " " + paper.summary))
            self._token_cache[paper.id] = cached
        return cached

    def tfidf_vectors(self, papers: Sequence[Rankable]) -> dict[str, dict[str, float]]:
        """Unit-length tf-idf vectors; terms seen in a single paper are dropped."""
        counts = {paper.id: self.paper_tokens(paper) for paper in papers}
        frequency: Counter[str] = Counter()
        for counter in counts.values():
            frequency.update(counter.keys())  # document frequency; Counter.update runs in C
        total = len(counts)
        idf = {term: math.log(total / docs) for term, docs in frequency.items() if docs > 1}
        vectors: dict[str, dict[str, float]] = {}
        for paper_id, counter in counts.items():
            weighted = {term: count * idf[term] for term, count in counter.items() if term in idf}
            norm = math.sqrt(sum(value * value for value in weighted.values())) or 1
            vectors[paper_id] = {term: value / norm for term, value in weighted.items()}
        return vectors

    def cached_vectors(self, papers: Sequence[Rankable]) -> dict[str, dict[str, float]]:
        """Vectors reused across feed rebuilds: votes, saves and opens do not change paper text."""
        ids = frozenset(paper.id for paper in papers)
        if ids != self._vector_ids:
            self._vectors = self.tfidf_vectors(papers)
            self._vector_ids = ids
        return self._vectors

    def taste_scores(
        self, vectors: Mapping[str, dict[str, float]], weights: Mapping[str, float]
    ) -> dict[str, float]:
        """Similarity of every paper to the profile of weighted interactions, scaled to -1..1."""
        profile: dict[str, float] = {}
        for positive in (True, False):
            selected = {
                paper_id: weight
                for paper_id, weight in weights.items()
                if (weight > 0) == positive and paper_id in vectors
            }
            total = sum(abs(weight) for weight in selected.values())
            if not total:
                continue
            for paper_id, weight in selected.items():
                for term, value in vectors[paper_id].items():
                    profile[term] = profile.get(term, 0.0) + weight * value / total
        if not profile:
            return {}
        raw = {paper_id: _dot(profile, vector) for paper_id, vector in vectors.items()}
        top = max((abs(score) for paper_id, score in raw.items() if paper_id not in weights), default=0.0)
        return {paper_id: score / (top or 1.0) for paper_id, score in raw.items()}

    def diversify(
        self, ranked: Sequence[RankedPaper[Rankable]], vectors: Mapping[str, dict[str, float]]
    ) -> list[RankedPaper[Rankable]]:
        """MMR pass over the top candidates so near-identical papers do not fill the first screen."""
        policy = self._policy
        head = list(ranked[: policy.diversify_top])
        tail = list(ranked[policy.diversify_top :])
        sketches = {item.paper.id: _sketch(vectors.get(item.paper.id, {}), policy.sketch_terms) for item in head}
        # Inverted index over the head sketches: after each pick only the terms of the picked sketch
        # are propagated to its neighbours, instead of re-dotting it against every remaining paper.
        postings: dict[str, list[tuple[str, float]]] = {}
        for paper_id, sketch in sketches.items():
            for term, weight in sketch.items():
                postings.setdefault(term, []).append((paper_id, weight))
        nearest = {item.paper.id: 0.0 for item in head}  # max similarity to anything already picked
        picked: list[RankedPaper[Rankable]] = []
        while head:
            best = max(head, key=lambda item: item.rank * (1 - policy.diversity_penalty * nearest[item.paper.id]))
            head.remove(best)
            picked.append(best)
            similarity: dict[str, float] = {}
            for term, weight in sketches[best.paper.id].items():
                for other_id, other_weight in postings.get(term, ()):
                    if other_id != best.paper.id:
                        similarity[other_id] = similarity.get(other_id, 0.0) + weight * other_weight
            for other_id, value in similarity.items():
                if value > nearest[other_id]:
                    nearest[other_id] = value
        return picked + tail

    def rank(
        self,
        papers: Sequence[Rankable],
        *,
        votes: Mapping[str, int],
        now: datetime | None = None,
        saved: frozenset[str] = frozenset(),
        seen: frozenset[str] = frozenset(),
        vectors: Mapping[str, dict[str, float]] | None = None,
    ) -> list[RankedPaper[Rankable]]:
        """Order papers by quality x freshness x handled-sink, then spread near-duplicates."""
        policy = self._policy
        moment = now or datetime.now(UTC)
        weights: dict[str, float] = {paper_id: policy.taste_seen for paper_id in seen}
        weights |= {paper_id: policy.taste_saved for paper_id in saved}
        weights |= {
            paper_id: policy.taste_liked if vote > 0 else policy.taste_disliked
            for paper_id, vote in votes.items()
            if vote
        }
        vectors = self.cached_vectors(papers) if vectors is None else vectors
        taste = self.taste_scores(vectors, weights)
        titles = {paper.id: paper.title for paper in papers}
        liked = [
            paper_id
            for paper_id, weight in weights.items()
            if weight >= policy.taste_liked and paper_id in vectors
        ]
        ranked: list[RankedPaper[Rankable]] = []
        for paper in papers:
            age = age_days(paper.published, moment)
            keywords = len(paper.keywords)
            handled = paper.id in weights
            affinity = 0.0 if handled else taste.get(paper.id, 0.0)  # no self-boost
            domain = 1 - math.exp(-max(paper.score, 0) / policy.domain_decay)
            quality = (
                policy.base_quality
                + policy.domain_weight * domain
                + min(max(keywords - 1, 0), policy.keyword_bonus_cap) * policy.keyword_bonus
                + policy.taste_weight * affinity
            )
            rank = (
                max(quality, policy.min_quality)
                / (1 + age / policy.half_life_days)
                * (policy.handled_sink if handled else 1.0)
            )
            why: list[str] = []
            if keywords > 1:
                why.append(f"{keywords} keywords")
            if affinity > policy.why_taste_threshold and liked:
                nearest = max(liked, key=lambda other: _dot(vectors[other], vectors[paper.id]))
                why.append(f"like “{titles[nearest][:60]}”")
            elif affinity < -policy.why_taste_threshold:
                why.append("like your 👎")
            why.append("today" if age < 1 else f"{int(age)}d ago")
            ranked.append(RankedPaper(paper=paper, rank=rank, why=tuple(why)))
        ranked.sort(key=lambda item: -item.rank)
        return self.diversify(ranked, vectors)
