from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape
from rich.progress import Progress
from rich.table import Table

from trialdesignbench.calibration import (
    DEFAULT_CONCURRENCY,
    METRICS_COLUMNS,
    REVIEWERS_REQUIRED,
    CalibrationError,
    calibrate_judges,
    disagreements,
    failed_calls,
    judge_label,
    load_set,
    metrics_row,
    write_outputs,
)
from trialdesignbench.cli._console import console, err_console, fail, warn
from trialdesignbench.cli.grade import BACKENDS, judge_from_options
from trialdesignbench.judge import DEFAULT_JUDGE_MODEL, JUDGE_MODEL_ENV


def calibrate(
    set_dir: Annotated[Path, typer.Argument(help="Calibration set directory.")],
    out: Annotated[Path, typer.Option("--out", "-o", help="Output directory.")],
    judge_model: Annotated[
        list[str] | None,
        typer.Option(
            "--judge-model",
            help=f"Judge model as <provider>/<model>; provider must be one of "
            f"{BACKENDS}. Repeat to compare judges on the same answers "
            f"(default: ${JUDGE_MODEL_ENV}, then {DEFAULT_JUDGE_MODEL}).",
        ),
    ] = None,
    judge: Annotated[
        str | None,
        typer.Option(
            "--judge",
            help=f"{BACKENDS}, or fake (default: provider of --judge-model).",
        ),
    ] = None,
    judge_votes: Annotated[
        int, typer.Option("--judge-votes", min=1, help="Majority vote over K calls.")
    ] = 1,
    repeats: Annotated[
        int,
        typer.Option(
            "--repeats",
            min=1,
            help="Number of times each judge grades each answer to measure stability.",
        ),
    ] = 1,
    split: Annotated[
        str | None,
        typer.Option(
            "--split", help="Restrict to dev or holdout answers (default: all)."
        ),
    ] = None,
    concurrency: Annotated[
        int,
        typer.Option("--concurrency", min=1, help="Maximum concurrent judge calls."),
    ] = DEFAULT_CONCURRENCY,
    fake_verdict: Annotated[
        str, typer.Option("--fake-verdict", help="Verdict for --judge fake.")
    ] = "pass",
) -> None:
    """Compare judge verdicts against reviewer labels on a calibration set.

    Exits 0 when every criterion is judged, or 3 when any judge call fails.
    """
    if split not in (None, "dev", "holdout"):
        fail("--split must be dev or holdout")
    # Validate the set and judge options before calling any paid API.
    try:
        answers = load_set(set_dir)
    except CalibrationError as exc:
        fail(str(exc))
    models: list[str | None] = list(judge_model) if judge_model else [None]
    factories = [
        partial(judge_from_options, judge, model, judge_votes, fake_verdict)
        for model in models
    ]
    for factory in factories:
        factory()
    n_calls = (
        len(factories) * repeats * sum(split in (None, a.labels.split) for a in answers)
    )
    try:
        with Progress(console=err_console, transient=True) as progress:
            task = progress.add_task("judging", total=n_calls)
            run = calibrate_judges(
                set_dir,
                factories,
                repeats=repeats,
                split=split,  # type: ignore[arg-type]
                concurrency=concurrency,
                progress=lambda: progress.advance(task),
            )
    except CalibrationError as exc:
        fail(str(exc))
    write_outputs(run, out)
    report = run.report
    s = report.calibration_set
    judged = len({j.answer_id for j in report.judges[0].judgments})
    table = Table(
        title=f"Judge calibration on {escape(s.name)} ({judged} answer(s)"
        + (f" of the {report.split} split" if report.split else "")
        + f", {report.repeats} repeat(s))"
    )
    for column in ("Judge", *METRICS_COLUMNS):
        table.add_column(column)
    for c in report.judges:
        table.add_row(escape(judge_label(c.judge)), *metrics_row(c.overall))
    console.print(table)
    for c in report.judges:
        label = escape(judge_label(c.judge))
        for j in disagreements(c):
            console.print(
                f"[yellow]{label}[/yellow] {escape(j.answer_id)} "
                f"{escape(j.criterion_id)}: expected {j.expected}, judged "
                f"{', '.join(j.verdicts)}",
                highlight=False,
            )
        if failed := failed_calls(c):
            err_console.print(
                f"[bold red]error:[/bold red] {label}: "
                f"{sum(n for _, n, _ in failed)} of {judged * report.repeats} judge "
                f"call(s) failed, the first with: {escape(failed[0][2])}",
                highlight=False,
            )
    if s.reviewed_answers < s.answers:
        warn(
            f"{s.answers - s.reviewed_answers} of {s.answers} answer(s) have draft "
            f"labels confirmed by fewer than {REVIEWERS_REQUIRED} reviewers"
        )
    console.print(f"wrote {escape(str(out / 'calibration.md'))}")
    if any(c.overall.error for c in report.judges):
        raise typer.Exit(3)
