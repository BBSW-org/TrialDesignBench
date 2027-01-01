# Reproducibility

Each stage writes provenance metadata into its output artifacts so you can
trace a score back to the dataset, image, agent configuration, and grader that
produced it.

| Artifact | Recorded provenance |
| --- | --- |
| `dataset.json` | Schema version, dataset version, package version, task content digests, and dataset digest |
| `task.json` | Source submission ID, reviewer, `submittedAt`, intake file SHA-256, selection rule, and document SHA-256 |
| `tdb-build.json` | Dataset digest, package version, prompt template SHA-256, image reference, image pins, grader source, and timestamp |
| `task.toml` `[metadata]` | Dataset version and digest, task digest, template SHA-256, and verifier base image |
| `tdb-run.json` | Package and Harbor versions, dataset and task digests, image reference and digest, agents, models, agent versions, reasoning effort levels (or harness default), auth mode, skills, judge model, effective network policy (agent phase and setup allowlists, setup hosts per agent, disabled tools, and canary flag), repository git SHA, command, timestamps, and exit code |
| `grade.json` | Scoring version, package version, judge model, judge prompt SHA-256, SDK version, votes, rubrics SHA-256, and submission file hashes |
| `report.json` | Package and scoring versions, pass threshold, and source directories |

Harbor also writes `lock.json` for each job and trial, recording task digests,
skill digests, and git commits.

## Pins

- Python dependencies are locked in `uv.lock`, and `[tool.uv] exclude-newer =
  "7 days"` prevents resolving packages published within the past week.
- The shared Docker image pins R, the CRAN snapshot date, Node, `uv`, the agent
  CLIs, and the skills commit (see [Environment](environment.md)), and installs
  the grader using dependencies exported from `uv.lock`. Agents installed by
  Harbor at setup (`grok-build`) receive their pinned version via Harbor's
  agent `version` kwarg. The image records every agent pin as a label checked
  by `tdb run`.
- Scoring rules carry a `scoring_version` field. Changing weights or
  aggregation requires incrementing `scoring_version`, and `tdb report` rejects
  grades scored under another version.
- Every `grade.json` records the SHA-256 hash of the judge prompt and response
  schema.

## Rescore recorded runs

Because grading runs independently of agent inference, updating rubrics or the
grader does not require rerunning agents. Use `tdb regrade` to rescore recorded
Harbor trials through `harbor job regrade`, or run `tdb grade` directly on any
saved submission directory.
