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

`tdb report` accepts two kinds of directories:

- Harbor job directories: reads each trial's `result.json` and
  `verifier/grade.json`. A trial without a readable `grade.json` counts as an
  errored trial with score 0, because `reward.json` does not record which
  scoring rules produced its number. The job's `config.json` defines the
  expected task set.
- Standalone grade directories: reads `<task_id>/grade.json` files produced by
  `tdb grade` without Harbor. The directory name becomes the model label so
  external submissions appear on the same leaderboard.

Every input grade must match the installed package's scoring version. If a
grade uses a different scoring version, `tdb report` exits with an error
because scores from different rule versions are not comparable. Regrade the job
with [`tdb regrade`](run.md#regrade) using tasks built by the installed
package, or generate the report with the package version that originally graded
it.

## Aggregation

`tdb report` groups trials by agent, model, effort, and task. It reads the
effort level from each trial's agent kwargs (`reasoning_effort`, or `variant`
for earlier OpenCode 1.x jobs). Trials run at the harness default and all
standalone directories receive the label `default`. Agent names match
`tdb run --agent`: Harbor records its OpenCode 2 adapter as `opencode-v2`,
which `tdb report` maps back to `opencode` so OpenCode 2 and earlier OpenCode
1.x trials appear under the same agent name.

- Per task metrics: mean, minimum, and maximum score across attempts, plus
  whether all attempts meet `--threshold` (a pass^k style metric).
- Agent, model, and effort metrics: `mean_score` averages over all expected
  tasks. Unattempted tasks score 0 and appear as missing. Errored trials (agent
  crash, missing verifier output, or grade status `error`) score 0 and appear
  in the error list.
- Breakdowns: averages of trial rubric breakdowns by question type, design
  element, and rubric dimension.
- Penalty tracking: `rubric_penalty` reports the mean rubric score lost to
  `Deduct` criteria (see [Grade](grade.md#scoring)).
- Usage totals: token and cost totals come from each trial trajectory's
  `final_metrics`, falling back to Harbor's `agent_result`.

Any trial with a status other than `graded`, or with network violations, is
listed with its failure reasons.

## Canary

If a job includes a network canary trial that did not pass, `tdb report` exits
with an error. Canary trials are excluded from benchmark scores.
