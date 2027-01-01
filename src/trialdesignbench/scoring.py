"""Versioned scoring rules implemented as pure functions without I/O.

Increment `SCORING_VERSION` whenever these rules change so reports reject
grades computed under mismatched versions.

Rubrics contain two criterion kinds (`ScoringKind`). An `Add` criterion is a
requirement whose weight is earned on `pass`. A `Deduct` criterion is a
specific error (such as a false claim or wrong method) whose weight is
subtracted from earned credit on `fail`. The denominator includes only `Add`
weights, so a complete answer with no errors scores 1, an empty answer scores
0, and avoiding errors earns no extra credit.

Only `pass` and `fail` verdicts affect scores. `unclear` verdicts earn no
credit and incur no penalty. Question scores clamp at 0 so penalties on one
question cannot subtract credit from another.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from trialdesignbench.schema import (
    CriterionResult,
    QuestionGrade,
    ScoringKind,
    Verdict,
)

SCORING_VERSION = "2"

DEFAULT_WEIGHTS: Mapping[str, float] = {"High": 3.0, "Medium": 2.0, "Low": 1.0}
CREDIT: ScoringKind = "Add"
PENALTY: ScoringKind = "Deduct"
NON_BLOCKING_CHECKS = frozenset({"numeric_format"})


@dataclass(frozen=True)
class ScoringConfig:
    weights: Mapping[str, float] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    version: str = SCORING_VERSION

    def weight(self, importance: str) -> float:
        try:
            return float(self.weights[importance])
        except KeyError as exc:
            raise ValueError(
                f"No weight configured for importance {importance!r}"
            ) from exc


@dataclass(frozen=True)
class QuestionScore:
    score: float | None
    earned: float
    penalty: float
    possible: float
    counts: dict[str, int]


def verdict_counts(results: Iterable[CriterionResult]) -> dict[str, int]:
    """Counts criterion verdicts by kind."""
    counts = {"pass": 0, "fail": 0, "unclear": 0, "error": 0}
    for r in results:
        counts[r.verdict] += 1
    return counts


def score_question(
    results: Sequence[CriterionResult], config: ScoringConfig | None = None
) -> QuestionScore:
    """Computes a question score from passed `Add` and failed `Deduct` criteria.

    `unclear` and `error` verdicts contribute neither credit nor penalty.
    Scores clamp at 0. Returns `score=None` when the question has no `Add`
    criteria.
    """
    config = config or ScoringConfig()
    possible = earned = penalty = 0.0
    for r in results:
        weight = config.weight(r.importance)
        if r.scoring == CREDIT:
            possible += weight
            earned += weight if r.verdict == "pass" else 0.0
        elif r.verdict == "fail":
            penalty += weight
    return QuestionScore(
        score=max(0.0, earned - penalty) / possible if possible else None,
        earned=earned,
        penalty=penalty,
        possible=possible,
        counts=verdict_counts(results),
    )


def mean(values: Iterable[float]) -> float | None:
    """Returns the arithmetic mean, or None if `values` is empty."""
    vals = list(values)
    return sum(vals) / len(vals) if vals else None


def task_rubric_score(questions: Sequence[QuestionGrade]) -> float | None:
    """Returns the mean score across scored questions."""
    return mean(q.score for q in questions if q.score is not None)


def task_rubric_penalty(questions: Sequence[QuestionGrade]) -> float | None:
    """Returns the mean score lost to penalties across scored questions.

    Adding `task_rubric_score` and `task_rubric_penalty` recovers the mean of
    `earned_weight / possible_weight` before penalties.
    """
    return mean(
        q.earned_weight / q.possible_weight - q.score
        for q in questions
        if q.score is not None
    )


def dimension_means(
    questions: Sequence[QuestionGrade], config: ScoringConfig | None = None
) -> dict[str, float]:
    """Computes pooled scores per rubric dimension weighted across questions.

    Within each question and dimension, credit minus penalties clamps at 0.
    The dimension score divides the sum of clamped net weights by the sum of
    `Add` weights, so penalties stay scoped to their own question and rubric
    dimension.

    Extraction questions have no dimension and are pooled under `extraction`.
    Dimensions without `Add` criteria are omitted.
    """
    config = config or ScoringConfig()
    net: dict[str, float] = {}
    possible: dict[str, float] = {}
    for q in questions:
        if q.status == "unscorable":
            continue
        by_dimension: dict[str, list[CriterionResult]] = {}
        for r in q.criteria:
            by_dimension.setdefault(r.dimension or "extraction", []).append(r)
        for key, results in by_dimension.items():
            s = score_question(results, config)
            if s.possible:
                net[key] = net.get(key, 0.0) + max(0.0, s.earned - s.penalty)
                possible[key] = possible.get(key, 0.0) + s.possible
    return {k: net[k] / possible[k] for k in sorted(possible)}


def group_means(questions: Sequence[QuestionGrade], attr: str) -> dict[str, float]:
    """Returns mean question scores grouped by a `QuestionGrade` attribute."""
    groups: dict[str, list[float]] = {}
    for q in questions:
        if q.score is None:
            continue
        groups.setdefault(str(getattr(q, attr)), []).append(q.score)
    return {k: sum(v) / len(v) for k, v in sorted(groups.items())}


def majority_verdict(votes: Sequence[Verdict]) -> Verdict:
    """Returns the majority verdict across judge votes.

    Returns `error` if `votes` is empty or contains any `error` vote. Ties
    resolve to `unclear`, earning no credit and incurring no penalty.
    """
    if not votes:
        return "error"
    if "error" in votes:
        return "error"
    tally: dict[str, int] = {}
    for v in votes:
        tally[v] = tally.get(v, 0) + 1
    best = max(tally.values())
    winners = [v for v, n in tally.items() if n == best]
    if len(winners) != 1:
        return "unclear"
    winner = winners[0]
    assert winner in ("pass", "fail", "unclear")
    return winner  # type: ignore[return-value]


def reward_score(rubric_score: float | None, blocking_failures: Sequence[str]) -> float:
    """Returns `rubric_score` when all blocking checks pass, or 0 otherwise."""
    if blocking_failures or rubric_score is None:
        return 0.0
    return rubric_score
