"""Versioned scoring rules. Pure functions; no I/O.

Changing any rule here must bump `SCORING_VERSION` so reports never mix
scores computed under different rules.

A rubric holds two kinds of criteria (`ScoringKind`). An `Add` criterion is a
requirement: a `pass` earns its weight. A `Deduct` criterion is an error, such
as a false claim or a wrong method: a `fail` takes its weight off what the
question earned. The denominator is the weight of the `Add` criteria alone, so
an answer that meets every requirement and commits no error scores 1, an empty
answer scores 0, and an answer cannot earn credit for the errors it avoids.

Scores move only on a clear verdict. `unclear` earns no credit and costs no
penalty, and a question never scores below 0, so one question's penalties
cannot cancel the credit of another.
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
    """Count verdicts by kind."""
    counts = {"pass": 0, "fail": 0, "unclear": 0, "error": 0}
    for r in results:
        counts[r.verdict] += 1
    return counts


def score_question(
    results: Sequence[CriterionResult], config: ScoringConfig | None = None
) -> QuestionScore:
    """Weight of passed `Add` criteria minus failed `Deduct` ones, over `Add`.

    `unclear` and `error` verdicts earn nothing and cost nothing. The score is
    never below 0. Returns `score=None` when the question has no `Add`
    criteria (nothing to score).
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
    """Arithmetic mean, or None for no values."""
    vals = list(values)
    return sum(vals) / len(vals) if vals else None


def task_rubric_score(questions: Sequence[QuestionGrade]) -> float | None:
    """Mean score over scored questions."""
    return mean(q.score for q in questions if q.score is not None)


def task_rubric_penalty(questions: Sequence[QuestionGrade]) -> float | None:
    """Mean question score lost to penalties, over scored questions.

    The rubric score plus this is the mean of `earned_weight / possible_weight`:
    what the task would score if no `Deduct` criterion existed.
    """
    return mean(
        q.earned_weight / q.possible_weight - q.score
        for q in questions
        if q.score is not None
    )


def dimension_means(
    questions: Sequence[QuestionGrade], config: ScoringConfig | None = None
) -> dict[str, float]:
    """Score per rubric dimension, pooled across questions by weight.

    Each question's criteria of a dimension are scored as a question is:
    credit minus penalties, not below 0. The dimension's score is the sum of
    those over the sum of the `Add` weights. As in a question score, a
    penalty never reaches past its own question, and it counts in the
    dimension of the rubric that holds the `Deduct` criterion.

    Extraction questions have no dimension; they are pooled under
    `extraction`. A dimension without `Add` criteria is omitted.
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
    """Mean question score grouped by a QuestionGrade attribute."""
    groups: dict[str, list[float]] = {}
    for q in questions:
        if q.score is None:
            continue
        groups.setdefault(str(getattr(q, attr)), []).append(q.score)
    return {k: sum(v) / len(v) for k, v in sorted(groups.items())}


def majority_verdict(votes: Sequence[Verdict]) -> Verdict:
    """Majority across judge votes.

    Any `error` vote is an `error`. A tie is `unclear`, which moves no score:
    a tied requirement earns nothing and a tied penalty costs nothing.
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
    """Reward is the rubric score unless any gate failed, then 0."""
    if blocking_failures or rubric_score is None:
        return 0.0
    return rubric_score
