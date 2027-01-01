# Agent guidelines

These notes record lessons and internal constraints for AI agents working on
`trialdesignbench`. For general usage, CLI commands, and artifact layouts, read
the [user documentation](docs/articles/usage.md).

## Project mission

TrialDesignBench evaluates AI agents in clinical trial design, focusing on
reproducing published statistical designs and drafting new ones.

## Fixed architecture decisions

Do not relitigate these constraints:

1. Harbor is the execution backend. `trialdesignbench` owns the task schema,
   task materialization, grader, scoring rules, aggregation, and provenance.
   Harbor (v0.31.0) runs official agent harnesses in Docker.
2. Integrate with Harbor through files only: the task directory format, a
   generated `job.yaml` passed to `harbor run -c`, and the job directory Harbor
   writes. Do not `import harbor` in core modules. `harbor` stays in the
   optional extra `trialdesignbench[harbor]` to keep core dependencies minimal.
   The package requires Python 3.12+. The sole exception is the Harbor plugin
   `harbor_agents.py`: Harbor imports it inside its own process through the
   `import_path` in `job.yaml` (`tdb run` copies it beside the task copies and
   adds that directory to `PYTHONPATH`). It imports Harbor and the standard
   library only, and no `tdb` command imports it (a test checks both rules).
3. The grader is a pure function of submission artifacts, task rubrics, and
   judge configuration. It runs identically in a Harbor separate verifier
   container, standalone on any directory containing `output.json` and
   `output.R`, and in unit tests with `FakeJudge`.
4. Surface every grading error explicitly. A grading error must never produce a
   passing or silently partial score. Every error writes an explicit status in
   `grade.json` and sets the reward to 0. Read the "IMPORTANT NOTE FOR AI
   AGENTS" docstring in `src/trialdesignbench/grade.py` before changing grading
   logic, and ask the user when a case is ambiguous.
5. Keep rubrics hidden from the agent. Store them only in each task's `tests/`
   directory, which runs in a separate verifier container.
6. Use one shared, pinned Docker image for agent and verifier environments.
   Pins live in `trialdesignbench.environment.PINS`, and the Dockerfile `ARG`
   defaults must match them (enforced by a test).
7. Enforce closed book execution through four controls: allowlisted egress,
   disabled web tools in the harness, a trajectory scan in the grader, and a
   network canary.

## Module map

```text
src/trialdesignbench/
  schema.py        frozen Pydantic models (extra="forbid", schema_version)
  dataset.py       intake JSON to canonical dataset; load, check, attach document
  build.py         canonical dataset to Harbor task directories
  environment/     Dockerfile, install scripts, image pins, build and check commands
  providers.py     model providers (name, key variable, API host) shared by
                   agents and judges; `<provider>/` prefix of every model string
  judge.py         Judge protocol, JudgeBackend, one ApiJudge per provider
                   (AnthropicJudge, OpenaiJudge, XaiJudge with lazily imported
                   official SDKs; OpencodeGoJudge with the stdlib), FakeJudge
  grade.py         deterministic checks, rubric judging, and outputs (delicate)
  scoring.py       versioned scoring rules, pure functions
  calibration.py   judge calibration: calibration sets, metrics, report
  agents.py        supported agents: providers, credentials, hosts, closed book settings
  harbor_agents.py Harbor plugin: Harbor adapters that keep the instruction off
                   exec argv and env (an argument over 128 KiB kills the trial)
  run.py           job.yaml, allowlists, auth validation, plugin copy, harbor invocation
  canary.py        network canary Harbor task
  report.py        job and grade directories to ReportSummary and leaderboard
  provenance.py    digests, versions, git SHA, image digest
  templates/       packaged prompt template (versioned default)
  cli/             Typer and Rich; core modules do not import it
```

## Implementation notes

- Network policy has two phases per task: `[agent]` (during `agent.run()`,
  model API hosts only) and the `[environment]` baseline (during agent setup,
  plus install hosts for agents Harbor installs at setup). `tdb build` writes
  both as `allowed_hosts = []` with the markers `# tdb:agent-allowed-hosts` and
  `# tdb:environment-allowed-hosts`. `tdb run` fills them in task copies at
  `<jobs_dir>/<job_name>.tasks/`. Do not place files Harbor should keep inside
  a job directory, because Harbor deletes subdirectories without `result.json`
  on resume.
- `src/trialdesignbench/agents.py` is the single registry of supported agents
  (`AGENTS`) and unsupported ones (`REFUSED_AGENTS`), including their
  providers, credentials, hosts, pins, and closed book kwargs and environment
  variables. Keep `docs/articles/agents.md` and `README.md` synchronized with
  it (enforced by tests). Add an agent only if you can disable its web tools,
  limit its egress to the model API during `agent.run()`, and get an ATIF
  trajectory from Harbor (the grader returns an error without one).
- `tdb run` launches every agent through `import_path`
  (`tdb_harbor_agents:<harbor_class>`) instead of Harbor's agent `name`.
  Harbor resolves a valid `name` first and skips the plugin. The plugin classes
  subclass Harbor's adapters and change only how the rendered instruction
  reaches the CLI. Harbor's adapters for Claude Code, Codex, and OpenCode
  already deliver it through an uploaded file, so their plugin classes only
  guard that behavior. Grok Build's adapter still passes an argument, which its
  plugin class rewrites to `--prompt-file`. `name()`, `version()`, kwargs,
  credentials, and trajectories are inherited, so `result.json` records
  `claude-code`, `codex`, `grok-build`, or `opencode-v2`. A command that
  carries the instruction in an unrecognized way fails the trial with
  `InstructionTransportError`. Recheck the plugin tests against each new Harbor
  version before bumping the pin (verified on 0.31.0).
- Each agent has two names. `AgentProfile.name` is the name in `tdb`
  (`tdb run --agent`, manifests, reports), and `harbor_name` is Harbor's
  adapter name, which `result.json` records. They differ only for OpenCode:
  Harbor keeps its OpenCode 1.x adapter as `opencode` and calls the OpenCode 2
  adapter `opencode-v2`. `tdb report` maps the name back with
  `agents.name_from_harbor()`. Do not rename the agent in `tdb` when Harbor
  renames an adapter.
- Harbor's `grok-build` adapter reinstalls the CLI at every setup regardless of
  the image, so preinstalling it does not help. Give it `setup_hosts` and pass
  the pin as Harbor's `version` kwarg. Closed book settings that Harbor cannot
  overwrite (`/etc/grok/requirements.toml`, `/etc/opencode/opencode.json`)
  belong in the image, and a test checks that they match the profile. Every
  profile sets Harbor's shared `disable_web_search` kwarg explicitly. Validate
  new kwargs with `harbor agent schema <name>` because Harbor rejects unknown
  kwargs.
- Harbor passes an agent the API key for the model's provider. For a provider
  Harbor has no mapping for (`Provider.harbor_credential = False`, OpenCode
  Go), `tdb run` must write `agents[].model_api_key_name`. Without it, Harbor
  falls back to the adapter's default key and hands the agent another
  provider's credential (tested in `tests/test_harbor_agents.py` for every agent
  and provider).
- Separate verifiers do not get `tests/` uploaded at runtime, so
  `tests/Dockerfile` starts `FROM` the shared image and copies `test.sh` and
  `rubrics.json` in.
- A task whose document links to figures omits `docker_image`: its
  `environment/Dockerfile` builds `FROM` the shared image and copies the
  figures to `/app/images`. Pins and `check_image` still use the shared image
  recorded in `tdb-build.json`. Do not add any file from `tests/` to that build
  context.
- Harbor reads `reward` from `reward.json` as the primary metric. All values
  must be finite numbers.
- `tdb run` must never allow a host outside the host table (do not pass
  `--allow-agent-host` or `--allow-environment-host`), add MCP servers, or
  accept an agent version other than the pin. The
  `agents[].extra_allowed_hosts` entries repeat only the agent phase list from
  the task copies. An explicit list stops Harbor from adding the host of an
  inference endpoint resolved from the host environment (`*_BASE_URL`). A test
  compares Harbor's network plan against the host table.
- Changing scoring rules requires bumping `SCORING_VERSION`. Changing the judge
  prompt changes `judge_prompt_sha256()`, which every grade records.
- A criterion is either a requirement (`scoring: Add`) or a penalty
  (`scoring: Deduct`), named by `scoring.CREDIT` and `scoring.PENALTY`. Store
  verdicts from the answer's perspective for both kinds (`pass` is favorable,
  `fail` is unfavorable). Only the judge prompt treats penalties differently,
  and no downstream code inverts a verdict. Every criterion in a dataset is
  judged and scored: an unknown kind, or a question without an `Add` criterion,
  fails import instead of being skipped.
- Judges follow one naming convention documented in `judge.py` and
  `docs/articles/judge.md`: name everything after the provider in
  `providers.PROVIDERS`. Judge models use `<provider>/<model>`, the backend
  name is the provider name, the class is `<Provider>Judge` (capitalized
  segments with hyphens removed), and the SDK extra is `judge-<provider>`
  (`judge` installs all extras). Tests enforce the naming rule, extras, and
  documentation table. Do not add a judge under another name or accept
  unprefixed judge models.
- `tdb calibrate` evaluates a judge on a calibration set (`data/calibration/`)
  through the grader's `grade_question`, so prompt, contract, or voting changes
  are measured under the same path used in grading. Calibration reports
  describe judges only; keep them out of `tdb report` and the leaderboard.
  Labels (`labels.json`) must never reach the judge (checked by a test). After
  changing the judge prompt, run the pilot set with a live judge and compare
  with the previous run. Tune on `--split dev` and check `--split holdout` once
  at the end.
- Do not log API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `XAI_API_KEY`,
  `OPENCODE_API_KEY`) or OAuth tokens. Manifests record environment variable
  names only.

## Development environment

- Dependency management: use `uv`. Prefer `uv sync --dev` and `uv run ...`
  locally. `[tool.uv] exclude-newer = "7 days"`.
- Python pinning: pin workflows to the Python version from
  `actions/setup-python` using `--python ... --no-python-downloads`.
- Harbor: the `dev` group pins `harbor==0.31.0` (matching the `harbor` extra)
  so `harbor_agents.py` is type checked and tested against the adapters it
  subclasses. `uv run harbor` and `uv run tdb run` work in the dev environment.
  Do not add Harbor as a core dependency. To test another Harbor version,
  install it in an isolated environment (for example, `uv venv tmp/harbor-venv
  --python 3.12` and `uv pip install harbor==<version>` from outside the
  project directory so `exclude-newer` does not apply) and run
  `pytest tests/test_harbor_agents.py` with that interpreter plus `tdb run`
  with `tmp/harbor-venv/bin` on `PATH`.
- Docker and R tests: mark tests that need R or Docker with `requires_rscript`
  or `requires_docker` from `tests/conftest.py`.

## Quality gates

Run these checks before finishing a task:

```bash
uv run isort .
uv run ruff format
uv run ruff check
uv run mypy .
uv run pytest
uv run zensical build
```

All tools skip `.venv`, `vendor`, and `deps-src` as configured in
`pyproject.toml`.

## Documentation structure

- Shell examples: wrap commands with multiple arguments across lines using `\`
  continuations, with one positional argument or option/value pair per indented
  line. Keep the command and subcommands on the first line. Format Bash blocks
  with `shfmt -ln bash` using its default tab indentation. Use `text` fences
  for CLI usage synopses that include optional argument notation.
- Public docs: managed with Zensical in `docs/`.
- Articles: update `docs/articles/` for usage guides.
- Reference: update `docs/reference/` and `zensical.toml` for API changes.
- Synced files: `docs/scripts/sync.sh` copies `README.md` to `docs/index.md`
  and `CHANGELOG.md` to `docs/changelog.md`.
