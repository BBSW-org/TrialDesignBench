# Overview

`trialdesignbench` defines the task schema, task materialization, grader,
scoring rules, aggregation, and provenance for TrialDesignBench.
[Harbor](https://github.com/harbor-framework/harbor) executes agent harnesses
(Claude Code, Codex CLI, Grok Build, and OpenCode; see [Agents](agents.md))
inside Docker with concurrency, retries, trajectories, and token accounting.

`trialdesignbench` integrates with Harbor through files:

- Harbor task directories (`task.toml`, `instruction.md`, `environment/`, and
  `tests/`)
- A generated `job.yaml` passed to `harbor run -c`
- The job directory Harbor writes (`result.json`, `verifier/reward.json`,
  `verifier/reward-details.json`, and `agent/trajectory.json`)

Core modules do not import Harbor, so the base package stays minimal. Install
Harbor through the optional extra `trialdesignbench[harbor]`. Both packages
require Python 3.12+.

## Evaluation pipeline

```mermaid
flowchart TD
  intake["Curated intake JSON"] -->|tdb dataset import| dataset["Canonical dataset"]
  dataset -->|tdb build| tasks["Harbor task directories"]
  tasks -->|"tdb run<br/>(harbor run -c job.yaml)"| job["Harbor job directory"]
  job -->|tdb report| report["report.json"]
  job -->|"tdb regrade<br/>(harbor job regrade)"| job
```

Grading runs independently of inference. `tdb grade` takes submission
artifacts, hidden rubrics, and judge settings, and runs the same checks and
scoring inside Harbor's verifier container, standalone on any directory
containing `output.json` and `output.R`, and in tests.

## Quick start

Run these commands in sequence to import a dataset, build the image and tasks,
evaluate an agent, and generate a report:

```bash
# 1. Import curated submissions and protocol or SAP Markdown
uv run tdb dataset import \
	data/json/*.json \
	--out tmp/dataset \
	--documents path/to/docs
uv run tdb dataset check tmp/dataset

# 2. Build and verify the shared environment image
uv run tdb env build
uv run tdb env check --canary

# 3. Materialize Harbor tasks
uv run tdb build \
	tmp/dataset \
	--out tmp/tasks

# 4. Run an agent (requires trialdesignbench[harbor])
export ANTHROPIC_API_KEY=... # API key for the agent and default judge
uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--effort high \
	--n-attempts 3 \
	--canary

# 5. Aggregate trial results
uv run tdb report \
	"jobs/<job-name>" \
	--format md
```

Each stage has a dedicated guide:

- [Dataset](dataset.md): intake import, canonical layout, documents, and rubric
  criteria.
- [Environment](environment.md): shared image contents, pins, and network
  policy.
- [Build](build.md): Harbor task materialization and `task.toml` configuration.
- [Agents](agents.md): supported agents, credentials, reasoning effort, and
  closed book settings.
- [Closed book](closed-book.md): egress enforcement, hosted web tools, and why
  certain agents are unsupported.
- [Run](run.md): `job.yaml`, network allowlists, matrices, and regrading.
- [Grade](grade.md): deterministic checks, rubric judging, and scoring rules.
- [Judge](judge.md): judge models, credentials, and verifier network access.
- [Calibration](calibration.md): testing a judge against reviewer verdicts on
  fixed answers.
- [Report](report.md): aggregation and leaderboards.
- [Reproducibility](reproducibility.md): pinned components and recorded
  provenance.
