"""Calibrate a rubric judge against reviewers' verdicts on fixed answers.

A score is only as good as the judge behind it. A calibration set measures
one: it holds questions with their rubrics, several answers to each question
that differ in one respect at a time, and for every answer the verdict
reviewers expect for each criterion. `calibrate_judges` has a judge grade every
answer exactly as `tdb grade` does (the same `grade_question`, prompt, and
voting) and counts how its verdicts compare with the reviewers'.

    <set>/
      <question>/
        question.json    `CalibrationQuestion`: question, rubrics, source
        <answer>/
          output.json    the answer as an agent writes it, with one entry
          output.R       for a derivation question
          labels.json    `CalibrationLabels`; the judge never sees it

The results describe judges, never agents. They are written to their own
files and no leaderboard reads them.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from trialdesignbench.grade import (
    OUTPUT_JSON,
    OUTPUT_R,
    check_output_json,
    grade_question,
)
from trialdesignbench.judge import Judge
from trialdesignbench.provenance import digest_tree, package_version, utc_now
from trialdesignbench.schema import (
    CalibrationJudgment,
    CalibrationLabels,
    CalibrationMetrics,
    CalibrationQuestion,
    CalibrationReport,
    CalibrationSetInfo,
    CalibrationSplit,
    JudgeCalibration,
    JudgeInfo,
    RubricSet,
    Verdict,
)
from trialdesignbench.scoring import CREDIT, ScoringConfig

QUESTION_FILE = "question.json"
LABELS_FILE = "labels.json"
REVIEWERS_REQUIRED = 2
"""Independent reviewers an answer's labels need to count as reviewed."""
DEFAULT_CONCURRENCY = 8

JudgeFactory = Callable[[], Judge]
"""Makes the judge for one call, so concurrent calls share no state."""


class CalibrationError(ValueError):
    """Raised when a calibration set is invalid."""


@dataclass(frozen=True)
class CalibrationAnswer:
    """One answer to a calibration question, with the reviewers' labels."""

    id: str
    question: CalibrationQuestion
    entry: Mapping[str, Any]
    output_r: str | None
    labels: CalibrationLabels

    @property
    def reviewed(self) -> bool:
        return len(set(self.labels.reviewers)) >= REVIEWERS_REQUIRED


def _load(path: Path, model: Any, problems: list[str]) -> Any:
    try:
        return model.model_validate_json(path.read_text(encoding="utf-8"))
    except OSError as exc:
        problems.append(f"{path}: {exc.strerror or exc}")
    except ValidationError as exc:
        problems.append(f"{path}: invalid {model.__name__}: {exc}")
    return None


def _load_answer(
    answer_dir: Path, question: CalibrationQuestion, answer_id: str
) -> tuple[CalibrationAnswer | None, list[str]]:
    problems: list[str] = []
    labels: CalibrationLabels | None = _load(
        answer_dir / LABELS_FILE, CalibrationLabels, problems
    )
    # The answer must be one an agent could submit: same contract as a task.
    rubrics = RubricSet(task_id=answer_id, trial_id=answer_id, questions=(question,))
    check, entries = check_output_json(answer_dir / OUTPUT_JSON, rubrics)
    if check.status != "pass":
        problems.append(f"{answer_dir / OUTPUT_JSON}: {check.message}")
    r_path = answer_dir / OUTPUT_R
    output_r = r_path.read_text(encoding="utf-8") if r_path.is_file() else None
    if output_r is None and question.question.question_type == "derivation_required":
        problems.append(f"{r_path}: a derivation question needs {OUTPUT_R}")
    if labels is not None:
        want = {c.criterion_id for _, c in question.criteria()}
        if missing := sorted(want - set(labels.labels)):
            problems.append(f"{answer_dir / LABELS_FILE}: no label for {missing}")
        if unknown := sorted(set(labels.labels) - want):
            problems.append(
                f"{answer_dir / LABELS_FILE}: labels for unknown criteria {unknown}"
            )
    if problems or labels is None:
        return None, problems
    answer = CalibrationAnswer(
        id=answer_id,
        question=question,
        entry=entries[question.question.id],
        output_r=output_r,
        labels=labels,
    )
    return answer, []


def load_set(set_dir: Path) -> list[CalibrationAnswer]:
    """Every answer of a calibration set, or a `CalibrationError` listing
    everything that is wrong with it."""
    if not set_dir.is_dir():
        raise CalibrationError(f"{set_dir} is not a directory")
    problems: list[str] = []
    answers: list[CalibrationAnswer] = []
    for question_dir in sorted(p for p in set_dir.iterdir() if p.is_dir()):
        question: CalibrationQuestion | None = _load(
            question_dir / QUESTION_FILE, CalibrationQuestion, problems
        )
        if question is None:
            continue
        ids = [c.criterion_id for _, c in question.criteria()]
        if len(set(ids)) != len(ids):
            problems.append(f"{question_dir / QUESTION_FILE}: duplicate criterion ids")
            continue
        if not any(c.scoring == CREDIT for _, c in question.criteria()):
            problems.append(f"{question_dir / QUESTION_FILE}: no `{CREDIT}` criteria")
        answer_dirs = sorted(p for p in question_dir.iterdir() if p.is_dir())
        if not answer_dirs:
            problems.append(f"{question_dir}: no answers")
        for answer_dir in answer_dirs:
            answer, found = _load_answer(
                answer_dir, question, f"{question_dir.name}/{answer_dir.name}"
            )
            problems += found
            if answer is not None:
                answers.append(answer)
    if not answers and not problems:
        problems.append(f"{set_dir}: no calibration questions")
    if problems:
        raise CalibrationError("\n".join(problems))
    return answers


def set_info(set_dir: Path, answers: Sequence[CalibrationAnswer]) -> CalibrationSetInfo:
    """What a report records about the set it ran on."""
    return CalibrationSetInfo(
        name=set_dir.resolve().name,
        digest=digest_tree(set_dir),
        questions=len({a.id.split("/")[0] for a in answers}),
        answers=len(answers),
        labels=sum(len(a.labels.labels) for a in answers),
        reviewed_answers=sum(a.reviewed for a in answers),
    )


def _rate(numerator: int, denominator: int) -> float | None:
    return numerator / denominator if denominator else None


def metrics(judgments: Iterable[CalibrationJudgment]) -> CalibrationMetrics:
    """Count how a group of judgments compares with the expected verdicts.

    `unclear` and `error` are never agreement. A false acceptance is a `pass`
    where reviewers expect `fail` (for a `Deduct` criterion: an error the
    judge missed), and a false rejection is a `fail` where they expect `pass`
    (for a `Deduct` criterion: a penalty the answer did not deserve).
    """
    items = list(judgments)
    pairs = [(j.expected, v) for j in items for v in j.verdicts]
    agree = sum(v == e for e, v in pairs)
    expected_fail = sum(e == "fail" for e, _ in pairs)
    expected_pass = sum(e == "pass" for e, _ in pairs)
    false_accept = sum((e, v) == ("fail", "pass") for e, v in pairs)
    false_reject = sum((e, v) == ("pass", "fail") for e, v in pairs)
    return CalibrationMetrics(
        labels=len(items),
        verdicts=len(pairs),
        agree=agree,
        agreement=_rate(agree, len(pairs)),
        expected_fail=expected_fail,
        false_accept=false_accept,
        false_acceptance=_rate(false_accept, expected_fail),
        expected_pass=expected_pass,
        false_reject=false_reject,
        false_rejection=_rate(false_reject, expected_pass),
        unclear=sum(v == "unclear" for _, v in pairs),
        error=sum(v == "error" for _, v in pairs),
        unstable=sum(len(set(j.verdicts)) > 1 for j in items),
    )


def _by(
    judgments: Sequence[CalibrationJudgment], attr: str
) -> dict[str, CalibrationMetrics]:
    groups: dict[str, list[CalibrationJudgment]] = {}
    for j in judgments:
        groups.setdefault(getattr(j, attr), []).append(j)
    return {k: metrics(v) for k, v in sorted(groups.items())}


@dataclass
class CalibrationRun:
    report: CalibrationReport
    exchanges: dict[tuple[int, int, str], list[dict[str, Any]]] = field(
        default_factory=dict
    )
    """Raw judge exchanges by (judge index, repeat, answer id)."""


def calibrate_judges(
    set_dir: Path,
    judges: Sequence[JudgeFactory],
    *,
    repeats: int = 1,
    split: CalibrationSplit | None = None,
    concurrency: int = DEFAULT_CONCURRENCY,
    progress: Callable[[], None] | None = None,
) -> CalibrationRun:
    """Have each judge grade every answer `repeats` times. Writes nothing.

    Every judge sees identical inputs. A judge call that fails is recorded as
    `error` verdicts, as in grading, and counted.
    """
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    if not judges:
        raise ValueError("at least one judge is needed")
    everything = load_set(set_dir)
    answers = [a for a in everything if split in (None, a.labels.split)]
    if not answers:
        raise CalibrationError(f"{set_dir}: no answers in split {split!r}")
    config = ScoringConfig()

    def run(unit: tuple[int, int, CalibrationAnswer]) -> Any:
        index, _, answer = unit
        result = grade_question(
            answer.question, answer.entry, answer.output_r, judges[index](), config
        )
        if progress is not None:
            progress()
        return result

    units = [
        (index, repeat, answer)
        for index in range(len(judges))
        for repeat in range(repeats)
        for answer in answers
    ]
    with ThreadPoolExecutor(max_workers=max(1, concurrency)) as pool:
        graded = list(pool.map(run, units))

    verdicts: dict[tuple[int, str, str], list[tuple[Verdict, str]]] = {}
    exchanges: dict[tuple[int, int, str], list[dict[str, Any]]] = {}
    for (index, repeat, answer), (grade, exchange) in zip(units, graded, strict=True):
        exchanges[index, repeat, answer.id] = exchange
        for result in grade.criteria:
            verdicts.setdefault((index, answer.id, result.criterion_id), []).append(
                (result.verdict, result.rationale)
            )
    calibrations = []
    for index, factory in enumerate(judges):
        judgments = []
        for answer in answers:
            for _, criterion in answer.question.criteria():
                label = answer.labels.labels[criterion.criterion_id]
                judged = verdicts[index, answer.id, criterion.criterion_id]
                judgments.append(
                    CalibrationJudgment(
                        answer_id=answer.id,
                        criterion_id=criterion.criterion_id,
                        criterion=criterion.criterion,
                        scoring=criterion.scoring,
                        split=answer.labels.split,
                        expected=label.expected,
                        expected_rationale=label.rationale,
                        verdicts=tuple(v for v, _ in judged),
                        rationales=tuple(r for _, r in judged),
                    )
                )
        calibrations.append(
            JudgeCalibration(
                judge=factory().info(),
                overall=metrics(judgments),
                by_scoring=_by(judgments, "scoring"),
                by_split=_by(judgments, "split"),
                judgments=tuple(judgments),
            )
        )
    report = CalibrationReport(
        package_version=package_version(),
        scoring_version=config.version,
        calibration_set=set_info(set_dir, everything),
        split=split,
        repeats=repeats,
        judges=tuple(calibrations),
        generated_at=utc_now(),
    )
    return CalibrationRun(report=report, exchanges=exchanges)


def judge_label(info: JudgeInfo) -> str:
    """How a report names a judge: its model, else its backend."""
    return info.model or info.name


def _count(numerator: int, denominator: int) -> str:
    """A rate with its denominator, which a small set needs to be read."""
    if not denominator:
        return "n/a"
    return f"{numerator}/{denominator} ({numerator / denominator:.1%})"


def metrics_row(m: CalibrationMetrics) -> list[str]:
    """The cells of one row of `METRICS_COLUMNS`."""
    return [
        _count(m.agree, m.verdicts),
        _count(m.false_accept, m.expected_fail),
        _count(m.false_reject, m.expected_pass),
        str(m.unclear),
        str(m.error),
        f"{m.unstable}/{m.labels}",
    ]


METRICS_COLUMNS = (
    "Agreement",
    "False acceptance",
    "False rejection",
    "Unclear",
    "Errors",
    "Unstable",
)


def disagreements(calibration: JudgeCalibration) -> list[CalibrationJudgment]:
    """Labels for which the judge returned a verdict the reviewers do not expect.

    A failed judge call is no verdict: `failed_calls` lists those.
    """
    return [
        j
        for j in calibration.judgments
        if any(v not in (j.expected, "error") for v in j.verdicts)
    ]


def failed_calls(calibration: JudgeCalibration) -> list[tuple[str, int, str]]:
    """Answers with failed judge calls: (answer id, failed repeats, first reason).

    A repeat counts as failed when any criterion of the answer came back as
    `error`. The API judges fail a whole call, so that is every criterion.
    """
    repeats: dict[str, set[int]] = {}
    reasons: dict[str, str] = {}
    for j in calibration.judgments:
        for repeat, (verdict, reason) in enumerate(
            zip(j.verdicts, j.rationales, strict=True)
        ):
            if verdict == "error":
                repeats.setdefault(j.answer_id, set()).add(repeat)
                reasons.setdefault(j.answer_id, reason)
    return [(answer, len(r), reasons[answer]) for answer, r in repeats.items()]


def _cell(text: str) -> str:
    return re.sub(r"\s+", " ", text).replace("|", "\\|").strip()


def render_markdown(report: CalibrationReport) -> str:
    """Markdown report: one row per judge, then each judge's disagreements."""
    s = report.calibration_set
    header = "| " + " | ".join(METRICS_COLUMNS) + " |"
    rule = "| --- " * len(METRICS_COLUMNS) + "|"
    lines = [
        "# TrialDesignBench judge calibration",
        "",
        (
            f"Set `{s.name}` (digest `{s.digest[:12]}`): {s.questions} question(s), "
            f"{s.answers} answer(s), {s.labels} labelled criteria. "
            f"{s.reviewed_answers} of {s.answers} answer(s) have labels agreed by "
            f"{REVIEWERS_REQUIRED} reviewers."
        ),
        "",
        (
            f"{report.repeats} repeat(s) per judge"
            + (f", `{report.split}` split only" if report.split else "")
            + f"; scoring version {report.scoring_version}; package "
            f"{report.package_version}."
        ),
        "",
        (
            "These figures describe the judge, not an agent, and belong to no "
            "leaderboard. With a set this small they are descriptive: read the "
            "counts, not only the rates."
        ),
        "",
        "| Judge | Votes " + header,
        "| --- | --- " + rule,
    ]
    for c in report.judges:
        lines.append(
            f"| {judge_label(c.judge)} | {c.judge.votes} | "
            + " | ".join(metrics_row(c.overall))
            + " |"
        )
    for c in report.judges:
        lines += [
            "",
            f"## {judge_label(c.judge)}",
            "",
            (
                f"Prompt sha256 `{c.judge.prompt_sha256[:12]}`, {c.judge.votes} "
                f"vote(s), temperature {c.judge.temperature}, SDK version "
                f"{c.judge.sdk_version}."
            ),
            "",
            "| Criteria " + header,
            "| --- " + rule,
        ]
        for title, group in (("Scoring", c.by_scoring), ("Split", c.by_split)):
            for key, m in group.items():
                lines.append(
                    f"| {title} `{key}` | " + " | ".join(metrics_row(m)) + " |"
                )
        failed = failed_calls(c)
        if failed:
            lines += [
                "",
                "### Failed judge calls",
                "",
                "| Answer | Failed repeats | First error |",
                "| --- | --- | --- |",
            ]
            lines += [
                f"| {answer} | {n}/{report.repeats} | {_cell(reason)} |"
                for answer, n, reason in failed
            ]
        disputed = disagreements(c)
        if not disputed:
            if not failed:
                lines += ["", "No disagreement with the reviewers."]
            continue
        lines += [
            "",
            "### Disagreements",
            "",
            "| Answer | Criterion | Expected | Judge | Judge's rationale | "
            "Reviewers' rationale |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for j in disputed:
            rationale = next(
                r
                for v, r in zip(j.verdicts, j.rationales, strict=True)
                if v not in (j.expected, "error")
            )
            lines.append(
                f"| {j.answer_id} | `{j.criterion_id}` ({j.scoring}): "
                f"{_cell(j.criterion)} | {j.expected} | {', '.join(j.verdicts)} | "
                f"{_cell(rationale)} | {_cell(j.expected_rationale)} |"
            )
    return "\n".join(lines) + "\n"


def write_outputs(run: CalibrationRun, out_dir: Path) -> None:
    """Write calibration.json, calibration.md, and the raw judge exchanges."""
    out_dir.mkdir(parents=True, exist_ok=True)
    report = run.report
    (out_dir / "calibration.json").write_text(
        report.model_dump_json(indent=2) + "\n", encoding="utf-8"
    )
    (out_dir / "calibration.md").write_text(render_markdown(report), encoding="utf-8")
    for (index, repeat, answer_id), exchanges in run.exchanges.items():
        info = report.judges[index].judge
        slug = re.sub(r"[^A-Za-z0-9._-]+", "-", judge_label(info))
        path = out_dir / "judge" / f"{index}-{slug}" / str(repeat) / f"{answer_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "answer_id": answer_id,
                    "repeat": repeat,
                    "judge": info.model_dump(mode="json"),
                    "exchanges": exchanges,
                },
                indent=2,
                ensure_ascii=False,
                default=str,
            )
            + "\n",
            encoding="utf-8",
        )
