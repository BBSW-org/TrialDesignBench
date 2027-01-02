from __future__ import annotations

import json
import re
import shutil
import subprocess
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.conftest import PILOT_SET, REPO, requires_rscript
from trialdesignbench.calibration import (
    REVIEWERS_REQUIRED,
    CalibrationAnswer,
    CalibrationError,
    calibrate_judges,
    disagreements,
    failed_calls,
    load_set,
    metrics,
    render_markdown,
    write_outputs,
)
from trialdesignbench.cli.main import app
from trialdesignbench.judge import (
    FakeJudge,
    JudgeArtifacts,
    JudgeOutput,
    build_user_message,
    judge_prompt_sha256,
)
from trialdesignbench.schema import (
    CalibrationJudgment,
    CalibrationReport,
    Criterion,
    Question,
    Verdict,
)
from trialdesignbench.scoring import SCORING_VERSION

runner = CliRunner()


@pytest.fixture(scope="module")
def answers() -> list[CalibrationAnswer]:
    return load_set(PILOT_SET)


@pytest.fixture
def pilot(tmp_path: Path) -> Path:
    """A copy of the pilot set that a test may break."""
    return Path(shutil.copytree(PILOT_SET, tmp_path / "pilot"))


def n_labels(answers: list[CalibrationAnswer]) -> int:
    return sum(len(a.labels.labels) for a in answers)


def reviewers_judge(answers: list[CalibrationAnswer]) -> Callable[[], FakeJudge]:
    """A judge that returns the reviewers' verdict for every criterion."""
    expected = {
        (json.dumps(a.entry, sort_keys=True), cid): label.expected
        for a in answers
        for cid, label in a.labels.labels.items()
    }

    def rule(criterion: Criterion, artifacts: JudgeArtifacts) -> Verdict:
        entry = json.dumps(artifacts.output_entry, sort_keys=True)
        return expected[entry, criterion.criterion_id]

    return lambda: FakeJudge(rule=rule)


# ---------------------------------------------------------------------------
# The pilot set
# ---------------------------------------------------------------------------


def test_pilot_set_covers_what_a_calibration_needs(
    answers: list[CalibrationAnswer],
) -> None:
    per_question = Counter(a.id.split("/")[0] for a in answers)
    assert len(per_question) >= 2 and min(per_question.values()) >= 5
    labels = Counter(
        (c.scoring, a.labels.labels[c.criterion_id].expected, a.labels.split)
        for a in answers
        for _, c in a.question.criteria()
    )
    # Both verdicts of both kinds, in the answers a prompt may be tuned on and
    # in the ones held out, or a rate would have no denominator.
    for scoring in ("Add", "Deduct"):
        for expected in ("pass", "fail"):
            for split in ("dev", "holdout"):
                assert labels[scoring, expected, split] > 0, (scoring, expected, split)
    for a in answers:
        assert a.labels.description and a.question.source
        assert all(label.rationale for label in a.labels.labels.values())


def test_pilot_penalties_do_not_mirror_a_requirement(
    answers: list[CalibrationAnswer],
) -> None:
    # A judge that derives a penalty from a requirement (requirement failed,
    # so penalty charged) must disagree with some label: no `Deduct`
    # criterion may have the expected verdicts of an `Add` criterion.
    by_question: dict[str, list[CalibrationAnswer]] = {}
    for a in answers:
        by_question.setdefault(a.id.split("/")[0], []).append(a)
    for name, group in by_question.items():
        criteria = [c for _, c in group[0].question.criteria()]
        expected = {
            c.criterion_id: [a.labels.labels[c.criterion_id].expected for a in group]
            for c in criteria
        }
        penalties = [c.criterion_id for c in criteria if c.scoring == "Deduct"]
        assert penalties, name
        for penalty in penalties:
            for c in criteria:
                if c.scoring == "Add":
                    assert expected[penalty] != expected[c.criterion_id], (
                        name,
                        penalty,
                        c.criterion_id,
                    )


def test_article_describes_the_pilot_as_it_is(answers: list[CalibrationAnswer]) -> None:
    article = (REPO / "docs" / "articles" / "calibration.md").read_text()
    text = " ".join(article.split())
    assert f"with {len(answers)} answers and {n_labels(answers)} labeled" in text
    for name, n in Counter(a.id.split("/")[0] for a in answers).items():
        assert re.search(rf"\| `{name}` \| \w+ \| {n} \|", article), name
    # The article marks labels as drafts while any answer lacks two reviewers,
    # and removes that notice once all answers are confirmed.
    assert REVIEWERS_REQUIRED == 2
    drafts = [a.id for a in answers if not a.reviewed]
    assert ("Pilot labels are drafts" in text) == bool(drafts)


@requires_rscript
def test_pilot_r_code_prints_the_reported_value(
    answers: list[CalibrationAnswer], tmp_path: Path
) -> None:
    has_mvtnorm = subprocess.run(
        ["Rscript", "-e", "library(mvtnorm)"], capture_output=True, check=False
    )
    if has_mvtnorm.returncode != 0:
        pytest.skip("needs the R package mvtnorm")
    derived = [a for a in answers if a.output_r is not None]
    assert derived
    for a in derived:
        script = tmp_path / f"{a.id.replace('/', '-')}.R"
        script.write_text(a.output_r or "")
        run = subprocess.run(
            ["Rscript", script.name],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
        )
        assert run.returncode == 0, (a.id, run.stderr)
        value = a.entry["output"]["dimensions"]["calculated_value"].split()[0]
        assert f"level = {value}" in run.stdout, (a.id, run.stdout)


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def judgment(
    expected: str, *verdicts: str, scoring: str = "Add"
) -> CalibrationJudgment:
    return CalibrationJudgment(
        answer_id="q/a",
        criterion_id="C/x/1",
        criterion="c",
        scoring=scoring,  # type: ignore[arg-type]
        split="dev",
        expected=expected,  # type: ignore[arg-type]
        expected_rationale="r",
        verdicts=verdicts,  # type: ignore[arg-type]
        rationales=("",) * len(verdicts),
    )


def test_metrics_keep_every_denominator() -> None:
    m = metrics(
        [
            judgment("pass", "pass", "pass"),
            judgment("pass", "fail", "pass"),  # one false rejection, unstable
            judgment("fail", "pass", "pass"),  # two false acceptances
            judgment("fail", "fail", "unclear"),  # unclear is no agreement
            judgment("fail", "error", "error"),  # nor is a judge error
        ]
    )
    assert (m.labels, m.verdicts) == (5, 10)
    assert (m.agree, m.agreement) == (4, 0.4)
    assert (m.false_accept, m.expected_fail) == (2, 6)
    assert m.false_acceptance == pytest.approx(2 / 6)
    assert (m.false_reject, m.expected_pass, m.false_rejection) == (1, 4, 0.25)
    assert (m.unclear, m.error, m.unstable) == (1, 2, 2)


def test_rates_without_a_denominator_are_none() -> None:
    m = metrics([judgment("pass", "pass")])
    assert m.false_acceptance is None and m.false_rejection == 0.0
    empty = metrics([])
    assert empty.agreement is None and empty.labels == 0


# ---------------------------------------------------------------------------
# Running a calibration
# ---------------------------------------------------------------------------


def test_judge_that_matches_the_reviewers(answers: list[CalibrationAnswer]) -> None:
    run = calibrate_judges(PILOT_SET, [reviewers_judge(answers)], repeats=2)
    report = run.report
    (c,) = report.judges
    assert c.overall.agreement == 1.0 and not disagreements(c)
    n = n_labels(answers)
    assert c.overall.labels == report.calibration_set.labels == n
    assert c.overall.verdicts == 2 * n and c.overall.unstable == 0
    assert set(c.by_scoring) == {"Add", "Deduct"}
    assert set(c.by_split) == {"dev", "holdout"}
    assert sum(m.labels for m in c.by_scoring.values()) == n
    assert report.scoring_version == SCORING_VERSION
    assert (report.repeats, report.split) == (2, None)
    assert c.judge.prompt_sha256 == judge_prompt_sha256() and c.judge.votes == 1
    assert report.calibration_set.answers == len(answers)
    assert report.calibration_set.reviewed_answers == 0
    assert "No disagreement with the reviewers." in render_markdown(report)


def test_lenient_and_strict_judges_are_told_apart() -> None:
    run = calibrate_judges(
        PILOT_SET,
        [lambda: FakeJudge(default="pass"), lambda: FakeJudge(default="fail")],
    )
    lenient, strict = (c.overall for c in run.report.judges)
    # Same answers and labels for both judges.
    assert (lenient.expected_fail, lenient.expected_pass) == (
        strict.expected_fail,
        strict.expected_pass,
    )
    assert lenient.false_acceptance == 1.0 and lenient.false_rejection == 0.0
    assert strict.false_acceptance == 0.0 and strict.false_rejection == 1.0
    # For a penalty, passing everything means missing every committed error.
    deduct = run.report.judges[0].by_scoring["Deduct"]
    assert deduct.false_accept == deduct.expected_fail == 6
    md = render_markdown(run.report)
    assert "### Disagreements" in md and "(Deduct)" in md


def test_split_limits_the_answers_judged(answers: list[CalibrationAnswer]) -> None:
    seen: list[str] = []

    class Spy(FakeJudge):
        def judge(
            self, question: Question, criteria: Any, artifacts: JudgeArtifacts
        ) -> JudgeOutput:
            seen.append(json.dumps(artifacts.output_entry, sort_keys=True))
            return super().judge(question, criteria, artifacts)

    run = calibrate_judges(PILOT_SET, [lambda: Spy(default="pass")], split="holdout")
    holdout = [a for a in answers if a.labels.split == "holdout"]
    assert sorted(seen) == sorted(json.dumps(a.entry, sort_keys=True) for a in holdout)
    assert set(run.report.judges[0].by_split) == {"holdout"}
    assert run.report.split == "holdout"
    # The report still describes the whole set it drew from.
    assert run.report.calibration_set.answers == len(answers)


def test_unstable_verdicts_are_counted(answers: list[CalibrationAnswer]) -> None:
    calls = Counter[str]()

    class Flaky(FakeJudge):
        def judge(
            self, question: Question, criteria: Any, artifacts: JudgeArtifacts
        ) -> JudgeOutput:
            key = json.dumps(artifacts.output_entry, sort_keys=True)
            calls[key] += 1
            self.default = "pass" if calls[key] % 2 else "fail"
            return super().judge(question, criteria, artifacts)

    run = calibrate_judges(PILOT_SET, [Flaky], repeats=2, concurrency=1)
    m = run.report.judges[0].overall
    n = n_labels(answers)
    assert m.unstable == m.labels == n and m.agree == n


def test_judge_failure_is_counted_not_hidden(
    answers: list[CalibrationAnswer],
) -> None:
    class Broken(FakeJudge):
        def judge(
            self, question: Question, criteria: Any, artifacts: JudgeArtifacts
        ) -> JudgeOutput:
            raise RuntimeError("no credentials")

    run = calibrate_judges(PILOT_SET, [Broken])
    m = run.report.judges[0].overall
    assert m.error == m.verdicts == n_labels(answers) and m.agree == 0
    assert m.false_accept == m.false_reject == 0
    # A failed call is reported once per answer, and is no disagreement.
    c = run.report.judges[0]
    failed = failed_calls(c)
    assert len(failed) == len(answers) and not disagreements(c)
    assert all(n == 1 and "no credentials" in reason for _, n, reason in failed)
    md = render_markdown(run.report)
    assert "### Failed judge calls" in md and "No disagreement" not in md
    assert md.count("no credentials") == len(answers)


def test_error_on_one_criterion_is_a_failed_call(
    answers: list[CalibrationAnswer],
) -> None:
    # A judge that loses a single criterion must not read as a clean report.
    lost = "C-003/answer/3"
    run = calibrate_judges(
        PILOT_SET, [lambda: FakeJudge(verdicts={lost: "error"}, default="pass")]
    )
    c = run.report.judges[0]
    failed = failed_calls(c)
    affected = {a.id for a in answers if lost in a.labels.labels}
    assert c.overall.error == len(failed) == len(affected) > 0
    assert {answer for answer, _, _ in failed} == affected
    md = render_markdown(run.report)
    assert "### Failed judge calls" in md
    assert "No disagreement with the reviewers." not in md


def test_judge_never_sees_the_labels(answers: list[CalibrationAnswer]) -> None:
    messages: list[str] = []

    class Spy(FakeJudge):
        def judge(
            self, question: Question, criteria: Any, artifacts: JudgeArtifacts
        ) -> JudgeOutput:
            messages.append(build_user_message(question, criteria, artifacts))
            return super().judge(question, criteria, artifacts)

    calibrate_judges(PILOT_SET, [Spy])
    assert len(messages) == len(answers)
    seen = "\n".join(messages)
    for a in answers:
        assert a.labels.description not in seen and a.question.source not in seen
        for label in a.labels.labels.values():
            assert label.rationale not in seen


def test_outputs(tmp_path: Path, answers: list[CalibrationAnswer]) -> None:
    run = calibrate_judges(PILOT_SET, [lambda: FakeJudge(default="pass")], repeats=2)
    out = tmp_path / "out"
    write_outputs(run, out)
    report = CalibrationReport.model_validate_json(
        (out / "calibration.json").read_text()
    )
    assert report == run.report
    md = (out / "calibration.md").read_text()
    assert md == render_markdown(report)
    assert "excluded from agent leaderboards" in md
    assert f"0 of {len(answers)} answer(s)" in md
    # A disagreement shows both sides: the judge's reason and the reviewers'.
    row = next(
        line
        for line in md.splitlines()
        if "subtract-alpha" in line and "(Deduct)" in line
    )
    assert "| fail | pass, pass | fake judge | The final level is 0.025" in row
    logs = sorted(p.relative_to(out / "judge") for p in (out / "judge").rglob("*.json"))
    assert len(logs) == 2 * len(answers)
    assert logs[0].as_posix() == "0-fake/0/fixed-sequence/alpha-split.json"


# ---------------------------------------------------------------------------
# Invalid sets fail before any judge is called
# ---------------------------------------------------------------------------


def _edit(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    data = json.loads(path.read_text())
    change(data)
    path.write_text(json.dumps(data))


def test_every_problem_of_a_set_is_reported(pilot: Path) -> None:
    fixed = pilot / "fixed-sequence"
    _edit(fixed / "correct" / "labels.json", lambda d: d["labels"].popitem())
    _edit(
        fixed / "alpha-split" / "labels.json",
        lambda d: d["labels"].update({"C-003/answer/9": d["labels"]["C-003/answer/1"]}),
    )
    _edit(
        fixed / "reversed-order" / "labels.json",
        lambda d: d["labels"]["C-003/answer/1"].update(expected="unclear"),
    )
    _edit(
        fixed / "invented-recycling" / "output.json",
        lambda d: d["output"][0]["output"].update(extracted_value=None),
    )
    (pilot / "two-look-alpha" / "subtract-alpha" / "output.R").unlink()
    (pilot / "pfs-new-therapy" / "correct" / "labels.json").unlink()
    (pilot / "empty-question").mkdir()
    with pytest.raises(CalibrationError) as caught:
        calibrate_judges(pilot, [lambda: FakeJudge()])
    message = str(caught.value)
    for expected in (
        "correct/labels.json: no label for ['C-003/answer/3']",
        "alpha-split/labels.json: labels for unknown criteria ['C-003/answer/9']",
        "reversed-order/labels.json: invalid CalibrationLabels",
        "invented-recycling/output.json:",
        "subtract-alpha/output.R: a derivation question needs output.R",
        "pfs-new-therapy/correct/labels.json: No such file",
        "empty-question/question.json: No such file",
    ):
        assert expected in message, expected


def test_question_needs_answers_and_add_criteria(pilot: Path) -> None:
    shutil.rmtree(pilot / "pfs-new-therapy")
    shutil.rmtree(pilot / "two-look-alpha")
    fixed = pilot / "fixed-sequence"
    for answer in [p for p in fixed.iterdir() if p.is_dir()]:
        shutil.rmtree(answer)

    def only_deduct(data: dict[str, Any]) -> None:
        for criterion in data["rubrics"][0]["criteria"]:
            criterion["scoring"] = "Deduct"

    _edit(fixed / "question.json", only_deduct)
    with pytest.raises(CalibrationError) as caught:
        load_set(pilot)
    assert "no `Add` criteria" in str(caught.value)
    assert "fixed-sequence: no answers" in str(caught.value)
    with pytest.raises(CalibrationError, match="not a directory"):
        load_set(pilot / "missing")
    (pilot / "empty").mkdir()
    with pytest.raises(CalibrationError, match="no calibration questions"):
        load_set(pilot / "empty")


def test_arguments_are_checked() -> None:
    with pytest.raises(ValueError, match="repeats"):
        calibrate_judges(PILOT_SET, [lambda: FakeJudge()], repeats=0)
    with pytest.raises(ValueError, match="at least one judge"):
        calibrate_judges(PILOT_SET, [])


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def test_cli_calibrate(tmp_path: Path) -> None:
    out = tmp_path / "out"
    r = runner.invoke(
        app,
        [
            "calibrate",
            str(PILOT_SET),
            "--judge",
            "fake",
            "--fake-verdict",
            "fail",
            "--repeats",
            "2",
            "--split",
            "dev",
            "--out",
            str(out),
        ],
    )
    assert r.exit_code == 0, r.output
    assert "Judge calibration on pilot" in r.output
    assert "confirmed by fewer than 2 reviewers" in r.output
    report = CalibrationReport.model_validate_json(
        (out / "calibration.json").read_text()
    )
    assert (report.repeats, report.split) == (2, "dev")
    assert report.judges[0].overall.false_rejection == 1.0


def test_cli_calibrate_rejects_bad_input(tmp_path: Path, pilot: Path) -> None:
    args = ["calibrate", str(pilot), "--judge", "fake", "--out", str(tmp_path / "o")]
    r = runner.invoke(app, [*args, "--split", "test"])
    assert r.exit_code == 1 and "--split must be dev or holdout" in r.output
    r = runner.invoke(app, [*args[:2], "--judge-model", "gpt", *args[4:]])
    assert r.exit_code == 1 and "must be <provider>/<model>" in r.output
    (pilot / "fixed-sequence" / "correct" / "labels.json").unlink()
    r = runner.invoke(app, args)
    assert r.exit_code == 1 and "labels.json" in r.output
    assert not (tmp_path / "o").exists()


def test_cli_calibrate_exits_3_when_a_judge_call_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Name the judge: the default follows TDB_JUDGE_MODEL, and a machine that
    # sets it and holds that provider's key would make real calls here.
    monkeypatch.delenv("TDB_JUDGE_MODEL", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = runner.invoke(
        app,
        [
            "calibrate",
            str(PILOT_SET),
            "--judge-model",
            "anthropic/claude-opus-5-6",
            "--split",
            "holdout",
            "--out",
            str(tmp_path),
        ],
    )
    assert r.exit_code == 3, r.output
    report = CalibrationReport.model_validate_json(
        (tmp_path / "calibration.json").read_text()
    )
    m = report.judges[0].overall
    assert m.error == m.verdicts > 0
    assert "6 of 6 judge call(s) failed" in " ".join(r.output.split())
