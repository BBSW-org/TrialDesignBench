"""Aggregates graded trials into benchmark reports and leaderboards.

Accepts Harbor job directories (trial directories containing `result.json` and
`verifier/grade.json`) and standalone directories of `<task_id>/grade.json`
files so external submissions can appear on the same leaderboard.

Unattempted and errored tasks score 0 and are listed explicitly.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from trialdesignbench import agents
from trialdesignbench.build import TASK_ORG
from trialdesignbench.canary import CANARY_TASK_ID, canary_result
from trialdesignbench.provenance import package_version, utc_now
from trialdesignbench.schema import (
    AgentAggregate,
    ReportSummary,
    TaskAggregate,
    TaskGrade,
    TrialSummary,
)
from trialdesignbench.scoring import SCORING_VERSION, mean

DEFAULT_THRESHOLD = 0.8


class ReportError(RuntimeError):
    pass


@dataclass
class _Trial:
    summary: TrialSummary
    grade: TaskGrade | None


def _task_id(task_name: str) -> str:
    prefix = f"{TASK_ORG}/"
    return (
        task_name[len(prefix) :]
        if task_name.startswith(prefix)
        else task_name.rsplit("/", 1)[-1]
    )


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _load_grade(path: Path) -> tuple[TaskGrade | None, str | None]:
    """Loads `grade.json` and checks its scoring version.

    Raises `ReportError` if the grade uses a different scoring version so
    scores computed under different rules are not combined.
    """
    if not path.is_file():
        return None, None
    raw = _read_json(path)
    version = raw.get("scoring_version") if isinstance(raw, dict) else None
    if isinstance(version, str) and version != SCORING_VERSION:
        raise ReportError(
            f"{path} was scored under scoring version {version}; this package "
            f"reports scoring version {SCORING_VERSION}. Regrade the job with "
            "`tdb regrade`, or report it with the package version that graded it."
        )
    try:
        return TaskGrade.model_validate_json(path.read_text(encoding="utf-8")), None
    except ValidationError as exc:
        return None, f"invalid grade.json: {exc.errors()[0]['msg']}"


def _usage(
    trial_dir: Path, result: dict[str, Any]
) -> tuple[int | None, int | None, float | None]:
    traj = _read_json(trial_dir / "agent" / "trajectory.json")
    if isinstance(traj, dict) and isinstance(traj.get("final_metrics"), dict):
        fm = traj["final_metrics"]
        return (
            fm.get("total_prompt_tokens"),
            fm.get("total_completion_tokens"),
            fm.get("total_cost_usd"),
        )
    ar = result.get("agent_result") or {}
    return ar.get("n_input_tokens"), ar.get("n_output_tokens"), ar.get("cost_usd")


def _summary_from_grade(
    trial_name: str,
    task_id: str,
    agent: str,
    model: str,
    grade: TaskGrade | None,
    grade_error: str | None,
    exception: str | None,
    usage: tuple[int | None, int | None, float | None] = (None, None, None),
    effort: str | None = None,
) -> TrialSummary:
    tokens_in, tokens_out, cost = usage
    common = {
        "trial_name": trial_name,
        "task_id": task_id,
        "agent": agent,
        "model": model,
        "effort": effort,
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "cost_usd": cost,
    }
    if grade is not None:
        status = {"ok": "graded", "zeroed": "zeroed", "error": "error"}[grade.status]
        return TrialSummary(
            **common,
            status=status,
            score=grade.score,
            rubric_score=grade.rubric_score,
            network_violations=len(grade.network_violations),
            zero_reasons=grade.zero_reasons,
            error=exception,
        )
    # A trial without a readable grade.json has no score: reward.json alone
    # does not say which scoring version produced it.
    error = grade_error or exception
    return TrialSummary(
        **common,
        status="error",
        score=0.0,
        rubric_score=None,
        network_violations=0,
        zero_reasons=(),
        error=error or "no verifier output",
    )


def load_job(job_dir: Path) -> tuple[list[_Trial], set[str], list[str]]:
    """Loads trials, expected task IDs, and canary failures from a Harbor job."""
    trials: list[_Trial] = []
    canary_failures: list[str] = []
    config = _read_json(job_dir / "config.json") or {}
    expected = {
        Path(t["path"]).name
        for t in config.get("tasks", [])
        if isinstance(t, dict) and t.get("path")
    }
    expected.discard(CANARY_TASK_ID)
    for trial_dir in sorted(p for p in job_dir.iterdir() if p.is_dir()):
        result = _read_json(trial_dir / "result.json")
        if not isinstance(result, dict):
            continue
        task_id = _task_id(str(result.get("task_name", trial_dir.name)))
        # Map Harbor's adapter name back to TrialDesignBench's agent name.
        agent = agents.name_from_harbor(
            (result.get("agent_info") or {}).get("name") or "unknown"
        )
        agent_cfg = (result.get("config") or {}).get("agent") or {}
        model = agent_cfg.get("model_name") or (
            ((result.get("agent_info") or {}).get("model_info") or {}).get("name")
            or "unknown"
        )
        # Read `--effort` from recorded kwargs; None indicates the harness default.
        effort = agents.effort_from_kwargs(agent, agent_cfg.get("kwargs") or {})
        exc = result.get("exception_info")
        exception = (
            f"{exc['exception_type']}: {exc['exception_message']}" if exc else None
        )
        if task_id == CANARY_TASK_ID:
            passed, reasons = canary_result(trial_dir)
            if exception:
                passed, reasons = False, [exception, *reasons]
            if not passed:
                canary_failures.append(
                    f"{job_dir.name}/{trial_dir.name}: {'; '.join(reasons)}"
                )
            continue
        grade, grade_error = _load_grade(trial_dir / "verifier" / "grade.json")
        summary = _summary_from_grade(
            trial_dir.name,
            task_id,
            agent,
            model,
            grade,
            grade_error,
            exception,
            _usage(trial_dir, result),
            effort,
        )
        trials.append(_Trial(summary, grade))
    return trials, expected, canary_failures


def load_standalone(root: Path) -> tuple[list[_Trial], set[str]]:
    """Loads trials from a standalone directory of `<task_id>/grade.json` files."""
    trials = []
    expected = set()
    for task_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        expected.add(task_dir.name)
        grade, grade_error = _load_grade(task_dir / "grade.json")
        summary = _summary_from_grade(
            f"{root.name}/{task_dir.name}",
            grade.task_id if grade else task_dir.name,
            "standalone",
            root.name,
            grade,
            grade_error,
            None,
        )
        trials.append(_Trial(summary, grade))
    return trials, expected


def is_job_dir(path: Path) -> bool:
    """Checks whether `path` has Harbor job directory structure."""
    return (path / "config.json").is_file() or any(
        (p / "result.json").is_file() for p in path.iterdir() if p.is_dir()
    )


def _mean_dicts(dicts: Iterable[dict[str, float]]) -> dict[str, float]:
    acc: dict[str, list[float]] = {}
    for d in dicts:
        for k, v in d.items():
            acc.setdefault(k, []).append(v)
    return {k: sum(v) / len(v) for k, v in sorted(acc.items())}


def effort_label(effort: str | None) -> str:
    """Returns the display label for `effort` (`default` if None)."""
    return effort if effort is not None else agents.DEFAULT_EFFORT


def aggregate(
    trials: Sequence[_Trial], task_ids: Sequence[str], threshold: float
) -> list[AgentAggregate]:
    """Aggregates trials by agent, model, and effort; unattempted tasks score 0."""
    groups: dict[tuple[str, str, str | None], list[_Trial]] = {}
    for t in trials:
        key = (t.summary.agent, t.summary.model, t.summary.effort)
        groups.setdefault(key, []).append(t)
    out = []
    for (agent, model, effort), group in sorted(
        groups.items(), key=lambda kv: (kv[0][0], kv[0][1], kv[0][2] or "")
    ):
        by_task: dict[str, list[_Trial]] = {}
        for t in group:
            by_task.setdefault(t.summary.task_id, []).append(t)
        tasks = []
        for task_id in task_ids:
            attempts = by_task.get(task_id, [])
            if not attempts:
                continue
            scores = [a.summary.score for a in attempts]
            tasks.append(
                TaskAggregate(
                    task_id=task_id,
                    n_attempts=len(scores),
                    mean=sum(scores) / len(scores),
                    min=min(scores),
                    max=max(scores),
                    all_attempts_pass=all(s >= threshold for s in scores),
                )
            )
        n_total = len(task_ids)
        grades = [t.grade for t in group if t.grade is not None]
        costs = [t.summary.cost_usd for t in group]
        out.append(
            AgentAggregate(
                agent=agent,
                model=model,
                effort=effort,
                # Over the full benchmark: an unattempted task counts as 0.
                mean_score=sum(t.mean for t in tasks) / n_total if n_total else 0.0,
                pass_rate=sum(t.all_attempts_pass for t in tasks) / n_total
                if n_total
                else 0.0,
                n_tasks_total=n_total,
                n_tasks_attempted=len(tasks),
                missing_tasks=tuple(sorted(set(task_ids) - set(by_task))),
                errored_trials=tuple(
                    t.summary.trial_name for t in group if t.summary.status == "error"
                ),
                tasks=tuple(tasks),
                by_question_type=_mean_dicts(g.by_question_type for g in grades),
                by_design_element=_mean_dicts(g.by_design_element for g in grades),
                by_dimension=_mean_dicts(g.by_dimension for g in grades),
                rubric_penalty=mean(
                    g.rubric_penalty for g in grades if g.rubric_penalty is not None
                ),
                input_tokens=sum(t.summary.input_tokens or 0 for t in group),
                output_tokens=sum(t.summary.output_tokens or 0 for t in group),
                cost_usd=None
                if any(c is None for c in costs)
                else sum(c or 0.0 for c in costs),
            )
        )
    return out


def build_report(
    sources: Sequence[Path],
    *,
    threshold: float = DEFAULT_THRESHOLD,
    task_ids: Sequence[str] | None = None,
    allow_canary_failure: bool = False,
) -> ReportSummary:
    """Builds a `ReportSummary` and raises `ReportError` if any canary failed."""
    trials: list[_Trial] = []
    expected: set[str] = set()
    canary_failures: list[str] = []
    for src in sources:
        if not src.is_dir():
            raise ReportError(f"{src} is not a directory")
        if is_job_dir(src):
            t, e, c = load_job(src)
            canary_failures += c
        else:
            t, e = load_standalone(src)
        trials += t
        expected |= e
    if canary_failures and not allow_canary_failure:
        raise ReportError(
            "network canary failed; cannot generate report:\n  "
            + "\n  ".join(canary_failures)
        )
    ids = (
        sorted(task_ids)
        if task_ids
        else sorted(expected | {t.summary.task_id for t in trials})
    )
    return ReportSummary(
        package_version=package_version(),
        scoring_version=SCORING_VERSION,
        threshold=threshold,
        sources=tuple(str(s) for s in sources),
        task_ids=tuple(ids),
        agents=tuple(aggregate(trials, ids, threshold)),
        trials=tuple(t.summary for t in trials),
        canary_failures=tuple(canary_failures),
        generated_at=utc_now(),
    )


def leaderboard(report: ReportSummary) -> list[dict[str, Any]]:
    """Returns leaderboard rows ranked by mean score, then pass rate."""
    rows = [
        {
            "rank": 0,
            "agent": a.agent,
            "model": a.model,
            "effort": effort_label(a.effort),
            "mean_score": round(a.mean_score, 4),
            "pass_rate": round(a.pass_rate, 4),
            "tasks_attempted": a.n_tasks_attempted,
            "tasks_total": a.n_tasks_total,
            "errored_trials": len(a.errored_trials),
            "cost_usd": a.cost_usd,
        }
        for a in sorted(report.agents, key=lambda a: (-a.mean_score, -a.pass_rate))
    ]
    for i, row in enumerate(rows, 1):
        row["rank"] = i
    return rows


def render_markdown(report: ReportSummary) -> str:
    """Renders a Markdown report with leaderboard, task tables, and flagged trials."""
    lines = [
        "# TrialDesignBench report",
        "",
        (
            f"Scoring version {report.scoring_version}; pass threshold "
            f"{report.threshold:g}; {len(report.task_ids)} task(s)."
        ),
        "",
        (
            "| Rank | Agent | Model | Effort | Mean score | Pass rate | Attempted "
            "| Errored trials |"
        ),
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for r in leaderboard(report):
        lines.append(
            f"| {r['rank']} | {r['agent']} | {r['model']} | {r['effort']} | "
            f"{r['mean_score']:.4f} | {r['pass_rate']:.4f} | "
            f"{r['tasks_attempted']}/{r['tasks_total']} | {r['errored_trials']} |"
        )
    for a in report.agents:
        lines += ["", f"## {a.agent} / {a.model} / {effort_label(a.effort)}", ""]
        lines += [
            "| Task | Attempts | Mean | Min | Max | All pass |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for ta in a.tasks:
            lines.append(
                f"| {ta.task_id} | {ta.n_attempts} | {ta.mean:.4f} | {ta.min:.4f} | "
                f"{ta.max:.4f} | {'yes' if ta.all_attempts_pass else 'no'} |"
            )
        if a.missing_tasks:
            lines += ["", f"Missing tasks (scored 0): {', '.join(a.missing_tasks)}"]
        if a.errored_trials:
            lines += ["", f"Errored trials (scored 0): {', '.join(a.errored_trials)}"]
        for title, data in (
            ("Question type", a.by_question_type),
            ("Design element", a.by_design_element),
            ("Rubric dimension", a.by_dimension),
        ):
            if data:
                lines += [
                    "",
                    f"{title} (rubric score): "
                    + ", ".join(f"{k} {v:.4f}" for k, v in data.items()),
                ]
        if a.rubric_penalty:
            lines += ["", f"Rubric score lost to penalties: {a.rubric_penalty:.4f}"]
    flagged = [t for t in report.trials if t.network_violations or t.status != "graded"]
    if flagged:
        lines += [
            "",
            "## Trials needing attention",
            "",
            "| Trial | Status | Violations | Reason |",
            "| --- | --- | --- | --- |",
        ]
        for t in flagged:
            reason = "; ".join(t.zero_reasons) or (t.error or "")
            lines.append(
                f"| {t.trial_name} | {t.status} | {t.network_violations} | {reason} |"
            )
    return "\n".join(lines) + "\n"
