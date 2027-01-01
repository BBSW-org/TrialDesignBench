# Report

```text
uv run tdb report \
  jobs/<job> \
  [more dirs...] \
  [--out report.json] \
  [--format table|json|md] \
  [--threshold 0.8] \
  [--task-ids ...]
```

## Inputs

- **Harbor job directories.** Each trial's `result.json` and
  `verifier/grade.json` are read. A trial without a readable `grade.json`
  is an errored trial and scores 0: `reward.json` alone does not say which
  rules produced its number. The job's `config.json` defines the expected
  tasks.
- **Standalone directories** of `<task_id>/grade.json` produced by `tdb grade`
  with no Harbor involved. The directory name is used as the model label, so
  external submissions sit on the same leaderboard.

Every grade must carry the scoring version of the installed package. A
grade scored under another version stops the report with an error, because
scores that follow different rules are not comparable. Regrade the job with
[`tdb regrade`](run.md#regrade) and tasks built by the installed version, or
report it with the package version that graded it.

## Aggregation

Trials are grouped by agent × model × effort × task. The effort level is
read from each trial's recorded agent kwargs (`reasoning_effort`, or
`variant` in jobs run with OpenCode 1.x); trials that ran at the harness
default, and all standalone directories, are labelled `default`. The agent
is the name given to `tdb run --agent`: Harbor records its OpenCode 2 adapter
as `opencode-v2`, which reports show as `opencode`, on the same rows as
trials of OpenCode 1.x from earlier jobs.

- Per task: mean, min, and max score over attempts, and "all attempts pass"
  (every attempt scores at least `--threshold`, a pass^k style metric).
- Per agent × model × effort: `mean_score` is the mean over **all expected tasks**;
  tasks never attempted count as 0 and are listed as missing. Trials that
  errored (agent crash, no verifier output, grade status `error`) score 0 and
  are listed.
- Breakdowns by question type, design element, and rubric dimension are the
  mean of the per-trial rubric breakdowns.
- `rubric_penalty` is the mean rubric score the trials lost to `Deduct`
  criteria (see [Grade](grade.md#scoring-scoring_version-2)).
- Token and cost totals come from each trial's trajectory `final_metrics`,
  falling back to Harbor's `agent_result`.

Every trial with a non-`graded` status or network violations is listed with
its reasons.

## Canary

If a job contains a network canary trial that did not pass, `tdb report`
refuses to report and exits with an error. Canary trials are never scored.
