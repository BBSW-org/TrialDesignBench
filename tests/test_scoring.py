from __future__ import annotations

import pytest

from trialdesignbench.schema import (
    CriterionResult,
    QuestionGrade,
    ScoringKind,
    Verdict,
)
from trialdesignbench.scoring import (
    SCORING_VERSION,
    ScoringConfig,
    dimension_means,
    majority_verdict,
    reward_score,
    score_question,
    task_rubric_penalty,
    task_rubric_score,
)


def cr(
    verdict: Verdict,
    importance: str = "High",
    scoring: ScoringKind = "Add",
    dimension: str = "",
) -> CriterionResult:
    return CriterionResult(
        criterion_id=f"P-1/x/{id(object())}",
        question_id="P-1",
        dimension=dimension,
        importance=importance,  # type: ignore[arg-type]
        scoring=scoring,
        verdict=verdict,
        rationale="",
    )


def deduct(verdict: Verdict, importance: str = "High", **kw: str) -> CriterionResult:
    return cr(verdict, importance, "Deduct", **kw)


def test_scoring_version() -> None:
    assert SCORING_VERSION == "2" and ScoringConfig().version == "2"


def test_weighted_question_score() -> None:
    # High(3) pass, Medium(2) fail, Low(1) pass -> 4 / 6
    results = [cr("pass", "High"), cr("fail", "Medium"), cr("pass", "Low")]
    s = score_question(results)
    assert s.score == pytest.approx(4 / 6)
    assert (s.earned, s.possible) == (4.0, 6.0)


def test_unclear_and_error_count_zero_and_are_counted() -> None:
    results = [cr("pass", "Low"), cr("unclear", "Low"), cr("error", "Low")]
    s = score_question(results)
    assert s.score == pytest.approx(1 / 3)
    assert s.counts == {"pass": 1, "fail": 0, "unclear": 1, "error": 1}


# Seven `Add` criteria of weight 17, all passed: the rubric of KD-3-01 P-002.
ALL_PASSED = [cr("pass", i) for i in ("Low", *["High"] * 4, "Medium", "Medium")]


def test_committed_error_takes_its_weight_off() -> None:
    clean = score_question([*ALL_PASSED, deduct("pass")])
    assert (clean.score, clean.earned, clean.penalty, clean.possible) == (1, 17, 0, 17)
    s = score_question([*ALL_PASSED, deduct("fail")])
    assert s.score == pytest.approx(14 / 17)
    assert (s.earned, s.penalty, s.possible) == (17.0, 3.0, 17.0)
    assert s.counts == {"pass": 7, "fail": 1, "unclear": 0, "error": 0}


def test_penalty_weight_follows_importance_and_adds_up() -> None:
    s = score_question([*ALL_PASSED, deduct("fail", "Medium"), deduct("fail", "Low")])
    assert s.penalty == 3.0 and s.score == pytest.approx(14 / 17)


@pytest.mark.parametrize("verdict", ["pass", "unclear", "error"])
def test_only_a_clear_error_costs_a_penalty(verdict: Verdict) -> None:
    s = score_question([cr("pass"), deduct(verdict)])
    assert s.score == 1.0 and s.penalty == 0.0
    assert s.counts[verdict] == 1 + (verdict == "pass")


def test_avoiding_an_error_earns_no_credit() -> None:
    # The denominator is the `Add` weight alone: a `Deduct` criterion adds
    # nothing to what an answer can earn, passed or not.
    s = score_question([cr("fail", "Medium"), deduct("pass")])
    assert (s.score, s.earned, s.possible) == (0.0, 0.0, 2.0)


def test_score_is_never_below_zero() -> None:
    s = score_question([cr("pass", "Low"), cr("fail"), deduct("fail")])
    assert s.score == 0.0
    assert (s.earned, s.penalty, s.possible) == (1.0, 3.0, 4.0)


def test_question_without_add_criteria_is_unscorable() -> None:
    s = score_question([deduct("fail")])
    assert s.score is None and s.possible == 0.0


def test_custom_weights() -> None:
    config = ScoringConfig(weights={"High": 10, "Medium": 1, "Low": 1})
    s = score_question([cr("pass", "High"), cr("fail", "Medium")], config)
    assert s.score == pytest.approx(10 / 11)


def qgrade(criteria: list[CriterionResult]) -> QuestionGrade:
    s = score_question(criteria)
    return QuestionGrade(
        question_id="P-1",
        question_type="derivation_required",
        design_element="Sample size and power",
        status="scored" if s.score is not None else "unscorable",
        score=s.score,
        earned_weight=s.earned,
        penalty_weight=s.penalty,
        possible_weight=s.possible,
        counts=s.counts,
        criteria=tuple(criteria),
    )


def test_task_score_and_dimensions() -> None:
    q1 = qgrade([cr("pass", dimension="Inputs used")])
    q2 = qgrade([cr("fail", dimension="Method"), cr("fail", dimension="Inputs used")])
    q3 = qgrade([])
    assert task_rubric_score([q1, q2, q3]) == 0.5
    assert task_rubric_penalty([q1, q2, q3]) == 0.0
    assert dimension_means([q1, q2]) == {"Inputs used": 0.5, "Method": 0.0}


def test_penalties_in_task_score_and_dimensions() -> None:
    # q1: (3 + 2 - 2) / 5; q2: 3 / 3. The penalty sits in the Method rubric.
    q1 = qgrade(
        [
            cr("pass", dimension="Inputs used"),
            cr("pass", "Medium", dimension="Method"),
            deduct("fail", "Medium", dimension="Method"),
        ]
    )
    q2 = qgrade([cr("pass", dimension="Method")])
    assert task_rubric_score([q1, q2]) == pytest.approx((3 / 5 + 1) / 2)
    # What penalties cost: the rubric score would be 1.0 without them.
    assert task_rubric_penalty([q1, q2]) == pytest.approx((2 / 5) / 2)
    assert dimension_means([q1, q2]) == {
        "Inputs used": 1.0,
        "Method": pytest.approx((2 + 3 - 2) / (2 + 3)),
    }
    # A dimension containing only `Deduct` criteria has no credit denominator.
    q3 = qgrade([cr("pass", dimension="Method"), deduct("fail", dimension="Other")])
    assert dimension_means([q3]) == {"Method": 1.0}


def test_penalty_stays_in_its_question_in_the_dimension_breakdown() -> None:
    # q1 earns 1 and is charged 3 in Method: its score and its share of the
    # dimension are 0, and q2's credit in the same dimension is untouched.
    q1 = qgrade(
        [cr("pass", "Low", dimension="Method"), deduct("fail", dimension="Method")]
    )
    q2 = qgrade([cr("pass", dimension="Method")])
    assert task_rubric_score([q1, q2]) == 0.5
    assert dimension_means([q1, q2]) == {"Method": pytest.approx(3 / 4)}
    # Without penalties the breakdown is the pooled pass fraction.
    q3 = qgrade([cr("fail", "Low", dimension="Method")])
    assert dimension_means([q2, q3]) == {"Method": pytest.approx(3 / 4)}


def test_penalty_lost_is_capped_by_the_credit_earned() -> None:
    q = qgrade([cr("pass", "Low"), cr("fail"), deduct("fail")])
    assert task_rubric_score([q]) == 0.0
    assert task_rubric_penalty([q]) == pytest.approx(1 / 4)


def test_tied_votes_move_no_score() -> None:
    tie = majority_verdict(["fail", "pass"])
    assert tie == "unclear"
    # A tied requirement earns nothing and a tied penalty costs nothing.
    assert score_question([cr("pass"), cr(tie)]).score == 0.5
    assert score_question([cr("pass"), deduct(tie)]).score == 1.0
    # A majority that the answer commits the error is charged.
    charged = majority_verdict(["fail", "pass", "fail"])
    assert score_question([cr("pass"), deduct(charged)]).score == 0.0
    # A failed vote is an error for a penalty as for a requirement.
    assert majority_verdict(["pass", "error", "pass"]) == "error"


def test_majority_vote() -> None:
    assert majority_verdict(["pass", "pass", "fail"]) == "pass"
    assert majority_verdict(["pass", "fail"]) == "unclear"
    assert majority_verdict(["pass", "error", "pass"]) == "error"
    assert majority_verdict([]) == "error"


def test_reward_gate() -> None:
    assert reward_score(0.7, []) == 0.7
    assert reward_score(0.7, ["output_r: fail"]) == 0.0
    assert reward_score(None, []) == 0.0
