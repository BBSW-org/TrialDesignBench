# trialdesignbench <img src="https://github.com/BBSW-org/TrialDesignBench/raw/main/docs/assets/logo.svg" align="right" width="120" />

[![PyPI version](https://img.shields.io/pypi/v/trialdesignbench)](https://pypi.org/project/trialdesignbench/)
![Python versions](https://img.shields.io/pypi/pyversions/trialdesignbench)
[![CI tests](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/ci-tests.yml/badge.svg)](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/ci-tests.yml)
[![Mypy check](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/mypy.yml/badge.svg)](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/mypy.yml)
[![Ruff check](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/ruff-check.yml/badge.svg)](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/ruff-check.yml)
[![Documentation](https://github.com/BBSW-org/TrialDesignBench/actions/workflows/docs.yml/badge.svg)](https://bbsw-org.github.io/TrialDesignBench/)
![License](https://img.shields.io/pypi/l/trialdesignbench)

TrialDesignBench is a benchmark for evaluating AI agents in clinical trial
design. It covers two tasks:

- Design reproduction: reproduce a statistical design in R from a Statistical
  Analysis Plan (SAP) or study protocol.
- Design generation: draft a new clinical trial design in R from clinical
  requirements.

## Architecture

`trialdesignbench` is a Python package that defines the task schema, task
materialization, grader, scoring rules, aggregation, and provenance.

[Harbor](https://github.com/harbor-framework/harbor) runs agent harnesses in
Docker. The package interacts with Harbor through files: task directories, a
generated `job.yaml`, the job directory Harbor writes, and a plugin referenced
in `job.yaml` that passes large instructions to agents through a file instead
of an exec argument. Supported agents:

- Claude Code (`claude-code`)
- Codex CLI (`codex`)
- Grok Build (`grok-build`)
- OpenCode (`opencode`)

Other Harbor agents are unsupported because they cannot run closed book
(without external web access). Reasoning effort is a standard run setting alongside the
agent and model. `tdb run` validates it before launch, records it in each job,
and keeps different effort levels separate in reports.

## Installation

```bash
uv add trialdesignbench           # dataset, build, grade, report
uv add "trialdesignbench[judge]"  # SDKs for all rubric judges (or one judge-<provider>)
uv add "trialdesignbench[harbor]" # Harbor to run agents
```

For local development:

```bash
git clone https://github.com/BBSW-org/TrialDesignBench.git
cd TrialDesignBench
uv sync --dev
```

## Quick start

Import curated submissions and protocol or SAP Markdown into a canonical
dataset:

```bash
uv run tdb dataset import \
	data/json/*.json \
	--out tmp/dataset \
	--documents docs/
uv run tdb dataset check tmp/dataset
```

Build the shared environment image and materialize Harbor tasks:

```bash
uv run tdb env build
uv run tdb build \
	tmp/dataset \
	--out tmp/tasks
```

Run an agent with the network canary, then aggregate the results. Export the
API key for the agent's model provider (`ANTHROPIC_API_KEY` in this example)
and the key for the rubric judge's provider (`ANTHROPIC_API_KEY` by default):

```bash
export ANTHROPIC_API_KEY=...
uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--effort high \
	--n-attempts 3 \
	--canary
uv run tdb report \
	"jobs/<job-name>" \
	--format md
```

To grade any directory containing `output.json` and `output.R` without Harbor,
run `tdb grade`:

```bash
uv run tdb grade \
	path/to/submission \
	--rubrics "tmp/dataset/<task_id>/rubrics.json" \
	--out "graded/<task_id>" \
	--trajectory path/to/trajectory.json
```

To check a judge against reviewer verdicts before using its scores, run
`tdb calibrate`:

```bash
uv run tdb calibrate \
	data/calibration/pilot \
	--judge-model anthropic/claude-opus-5-6 \
	--repeats 3 \
	--out tmp/calibration
```

Read the [documentation](https://bbsw-org.github.io/TrialDesignBench/) for the
dataset format, agent credentials, judge configuration, network policy,
grading rules, and reproducibility details.

## Design principles

- Hidden rubrics: agents receive the prompt template, question skeleton, and
  source document. Rubrics live only in each task's `tests/` directory, which
  runs in a separate verifier container.
- Decoupled grading: `tdb grade` depends only on the submission (`output.json`,
  `output.R`, and trajectory), the rubrics, and the judge configuration. It
  runs the same way inside Harbor, standalone, and in tests, so you can regrade
  recorded runs and compare external submissions.
- Explicit grading errors: every grading failure records an error status and
  sets the reward to 0. A missing R runtime or trajectory never produces a
  passing score.
- Enforced closed book execution: while the agent runs, egress is restricted to
  an allowlist of model API hosts. Web tools are disabled in the harness, the
  grader scans the trajectory for network violations, and a network canary
  checks the egress policy.
- Shared pinned image: both the agent and verifier run on one image containing
  R with a dated CRAN snapshot, Python, Node, pinned agent CLIs with closed
  book system settings, and
  [pharma skills](https://github.com/RConsortium/pharma-skills).
