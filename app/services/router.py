from collections.abc import Callable, Container
from dataclasses import dataclass

from app.services.catalog import PROVIDERS

WEIGHT_CAPACITY = 0.40
WEIGHT_EGRESS = 0.30
WEIGHT_PERMANENCE = 0.20
WEIGHT_FIT = 0.10
# With the free-tier guard on, these come before the other providers listed in its limits file.
PREFERRED_WITH_GUARD = frozenset({"r2", "b2", "gcp"})


@dataclass(frozen=True)
class Candidate:
    connection: object
    free_bytes: int


@dataclass(frozen=True)
class Evaluation:
    """Score components for one candidate, each already multiplied by its weight."""
    candidate: Candidate
    eligible: bool
    capacity: float = 0.0
    egress: float = 0.0
    permanence: float = 0.0
    fit: float = 0.0

    @property
    def score(self) -> float | None:
        if not self.eligible:
            return None
        return self.capacity + self.egress + self.permanence + self.fit


# A ranking orders eligible candidates; the highest key wins. Preview, placement and failover of
# one request all use the same one.
Ranking = Callable[[Evaluation], tuple]


def by_score(evaluation: Evaluation) -> tuple:
    """Without the free-tier guard: the weighted score."""
    return (evaluation.score, str(evaluation.candidate.connection.id))


def by_headroom(listed: Container[str]) -> Ranking:
    """With the guard on. `listed` are the providers in the limits file. First the group: preferred
    and listed, then other listed, then unlisted (only candidates if the file allows them). Within
    a group the most free headroom wins, and the score decides between equal headroom."""
    def key(evaluation: Evaluation) -> tuple:
        provider = evaluation.candidate.connection.provider
        group = 0 if provider not in listed else 2 if provider in PREFERRED_WITH_GUARD else 1
        return (group, evaluation.candidate.free_bytes, evaluation.score, str(evaluation.candidate.connection.id))
    return key


class SmartRouter:
    """Deterministic weighted placement policy from PRD FR-001, unless given another ranking."""

    def __init__(self, ranking: Ranking = by_score):
        self.ranking = ranking

    def evaluate(self, candidates: list[Candidate], size_bytes: int) -> list[Evaluation]:
        max_free = max((c.free_bytes for c in candidates if c.free_bytes >= size_bytes), default=0)
        results = []
        for candidate in candidates:
            if candidate.free_bytes < size_bytes or max_free == 0:
                results.append(Evaluation(candidate, False))
                continue
            spec = PROVIDERS[candidate.connection.provider]
            results.append(Evaluation(
                candidate, True,
                capacity=WEIGHT_CAPACITY * candidate.free_bytes / max_free,
                egress=WEIGHT_EGRESS * spec.inverse_egress,
                permanence=WEIGHT_PERMANENCE * (1.0 if spec.permanent else 0.5),
                fit=WEIGHT_FIT * (candidate.free_bytes - size_bytes) / candidate.free_bytes,
            ))
        return results

    def best(self, evaluations: list[Evaluation]) -> Evaluation | None:
        eligible = [e for e in evaluations if e.eligible]
        if not eligible:
            return None
        return max(eligible, key=self.ranking)

    def select(self, candidates: list[Candidate], size_bytes: int) -> Candidate | None:
        chosen = self.best(self.evaluate(candidates, size_bytes))
        return chosen.candidate if chosen else None
