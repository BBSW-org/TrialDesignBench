from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.table import Table

from trialdesignbench.cli._console import console, fail
from trialdesignbench.dataset import DatasetError
from trialdesignbench.grade import DEFAULT_RSCRIPT_TIMEOUT_SEC, grade_directory
from trialdesignbench.judge import (
    DEFAULT_JUDGE_MODEL,
    JUDGE_BACKENDS,
    JUDGE_MODEL_ENV,
    FakeJudge,
    Judge,
    make_judge,
)

BACKENDS = ", ".join(JUDGE_BACKENDS)


def judge_from_options(
    kind: str | None, model: str | None, votes: int, fake_verdict: str
) -> Judge:
    """The judge `--judge`, `--judge-model`, `--judge-votes`, and
    `--fake-verdict` select; exits with the reason when they are invalid."""
    if kind == "fake":
        if fake_verdict not in ("pass", "fail", "unclear"):
            fail("--fake-verdict must be pass, fail, or unclear")
        return FakeJudge(default=fake_verdict)  # type: ignore[arg-type]
    try:
        return make_judge(model, backend=kind, votes=votes)
    except ValueError as exc:
        fail(str(exc))


def grade(
    submission_dir: Annotated[
        Path, typer.Argument(help="Directory with output.json and output.R.")
    ],
    rubrics: Annotated[Path, typer.Option("--rubrics", help="Hidden rubrics.json.")],
    out: Annotated[Path, typer.Option("--out", "-o", help="Output directory.")],
    trajectory: Annotated[
        Path | None,
        typer.Option(
            "--trajectory",
            help="ATIF trajectory to scan (default: <submission>/trajectory.json, "
            "then /logs/agent/trajectory.json).",
        ),
    ] = None,
    judge: Annotated[
        str | None,
        typer.Option(
            "--judge",
            help=f"{BACKENDS}, or fake (default: the provider of --judge-model).",
        ),
    ] = None,
    judge_model: Annotated[
        str | None,
        typer.Option(
            "--judge-model",
            help=f"Judge model, <provider>/<model> with provider one of "
            f"{BACKENDS} (default: ${JUDGE_MODEL_ENV}, then {DEFAULT_JUDGE_MODEL}).",
        ),
    ] = None,
    judge_votes: Annotated[
        int, typer.Option("--judge-votes", min=1, help="Majority vote over k calls.")
    ] = 1,
    fake_verdict: Annotated[
        str, typer.Option("--fake-verdict", help="Verdict for --judge fake.")
    ] = "pass",
    rscript_timeout: Annotated[
        float, typer.Option("--rscript-timeout", help="Seconds for `Rscript output.R`.")
    ] = DEFAULT_RSCRIPT_TIMEOUT_SEC,
) -> None:
    """Grade one submission. Exit code 0 when graded, 3 when status is error."""
    try:
        run = grade_directory(
            submission_dir,
            rubrics,
            out,
            judge_from_options(judge, judge_model, judge_votes, fake_verdict),
            trajectory_path=trajectory,
            rscript_timeout_sec=rscript_timeout,
        )
    except DatasetError as exc:
        fail(str(exc))
    g = run.grade
    table = Table(title=f"{g.task_id}: {g.status}")
    table.add_column("Check")
    table.add_column("Status")
    table.add_column("Message", overflow="fold")
    colors = {"pass": "green", "fail": "red", "error": "bold red"}
    for c in g.checks:
        table.add_row(c.name, f"[{colors[c.status]}]{c.status}[/]", escape(c.message))
    console.print(table)
    console.print_json(
        data={
            "score": g.score,
            "rubric_score": g.rubric_score,
            "rubric_penalty": g.rubric_penalty,
            "deterministic_pass_fraction": g.deterministic_pass_fraction,
            "zero_reasons": list(g.zero_reasons),
        }
    )
    if g.status == "error":
        raise typer.Exit(3)
