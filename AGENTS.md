# Agent Guidelines

These notes capture project-specific lessons and internal constraints for AI
agents working on `trialdesignbench`. For general usage instructions, CLI
commands, and artifact structure, refer to the [User Documentation](docs/articles/usage.md).

## Project Mission

TrialDesignBench is a community-driven benchmark to evaluate AI agents in
clinical trial design, focusing on reproducibility and the drafting of new
statistical designs.

## Fixed architecture decisions (do not relitigate)

1. **Harbor is the execution backend, not the benchmark definition.** We own
   the task schema, task materialization, grader, scoring rules, aggregation,
   and provenance. Harbor (v0.31.0) runs first-party agent harnesses in Docker.
2. **Integrate with Harbor through files only**: the task directory format, a
   generated `job.yaml` passed to `harbor run -c`, and the job directory it
   writes. Never `import harbor` in core modules. `harbor` is the optional
   extra `trialdesignbench[harbor]`; the core stays light. The package
   requires Python 3.12+. The one exception is the Harbor plugin
   `harbor_agents.py`: Harbor imports it inside its own process through the
   `import_path` in `job.yaml` (`tdb run` copies it beside the task copies
   and puts that directory on `PYTHONPATH`); it imports Harbor and the
   standard library only, and no `tdb` command imports it (a test enforces
   both rules).
3. **The grader is a pure function of (submission artifacts, task rubrics,
   judge config).** It runs identically in a Harbor separate-verifier
   container, standalone on any directory with `output.json` and `output.R`,
   and in unit tests with `FakeJudge`.
4. **Fail loudly.** A grading error must never produce a passing or silently
   partial score. Every error is an explicit status in `grade.json` and zeroes
   the reward. Read the "IMPORTANT NOTE FOR AI AGENTS" docstring in
   `src/trialdesignbench/grade.py` before touching grading logic, and ask the
   user when a case is ambiguous.
5. **Rubrics are hidden from the agent.** They live only in each task's
   `tests/` directory, which runs in a separate verifier container.
6. **One shared, pinned Docker image** for agent and verifier environments.
   Pins live in `trialdesignbench.environment.PINS`; the Dockerfile `ARG`
   defaults must match them (a test enforces this).
7. **Closed book is enforced, not requested**: allowlisted egress, harness-level
   web tool disabling, a trajectory scan in the grader, and a network canary.

## Module map

```
src/trialdesignbench/
  schema.py        frozen pydantic models (extra="forbid", schema_version)
  dataset.py       intake JSON -> canonical dataset; load/check/attach-document
  build.py         canonical dataset -> Harbor task directories
  environment/     Dockerfile, install scripts, image pins, build/check commands
  providers.py     model providers (name, key variable, API host) shared by
                   agents and judges; `<provider>/` prefix of every model string
  judge.py         Judge protocol, JudgeBackend, one ApiJudge per provider
                   (AnthropicJudge, OpenaiJudge, XaiJudge with lazily imported
                   official SDKs; OpencodeGoJudge with the stdlib), FakeJudge
  grade.py         deterministic checks + rubric judging + outputs (delicate)
  scoring.py       versioned scoring rules, pure functions
  calibration.py   judge calibration: calibration sets, metrics, report
  agents.py        supported agents: providers, credentials, hosts, closed-book settings
  harbor_agents.py Harbor plugin: Harbor's adapters with the instruction kept off
                   exec argv and env (an argument over 128 KiB kills the trial)
  run.py           job.yaml, allowlists, auth validation, plugin copy, harbor invocation
  canary.py        network canary Harbor task
  report.py        job dirs / grade dirs -> ReportSummary + leaderboard
  provenance.py    digests, versions, git SHA, image digest
  templates/       packaged prompt template (versioned default)
  cli/             typer + rich; core modules never import it
```

## Implementation notes

- Network policy has two phases per task: `[agent]` (during `agent.run()`,
  model API hosts only) and the `[environment]` baseline (during agent setup,
  plus install hosts for agents Harbor installs at setup). `tdb build` writes
  both as `allowed_hosts = []` with the markers `# tdb:agent-allowed-hosts`
  and `# tdb:environment-allowed-hosts`; `tdb run` fills them in task copies
  at `<jobs_dir>/<job_name>.tasks/`. Never place files Harbor should keep
  inside a job directory: Harbor deletes subdirectories without
  `result.json` on resume.
- `src/trialdesignbench/agents.py` is the only list of supported agents
  (`AGENTS`) and refused ones (`REFUSED_AGENTS`), with their providers,
  credentials, hosts, pins, and closed-book kwargs/env. Keep
  `docs/articles/agents.md` and the README in sync (tests check this). An
  agent is supported only if its web tools can be disabled, its egress can be
  limited to the model API during `agent.run()`, and Harbor writes an ATIF
  trajectory (the grader errors without one).
- `tdb run` launches every agent through `import_path`
  (`tdb_harbor_agents:<harbor_class>`), never through Harbor's agent `name`:
  Harbor resolves a valid `name` first and would skip the plugin. The plugin
  classes subclass Harbor's adapters and change only how the rendered
  instruction reaches the CLI. Harbor's adapters for Claude Code, Codex, and
  OpenCode deliver it through an uploaded file themselves, so their classes
  only guard that; Grok Build's still passes an argument, which its class
  rewrites to `--prompt-file`. `name()`, `version()`, kwargs, credentials,
  and trajectories are inherited, so `result.json` says `claude-code`,
  `codex`, `grok-build`, or `opencode-v2`. A command that carries the
  instruction in a way the plugin has no rule for fails the trial with
  `InstructionTransportError`. Re-check the plugin's tests against each new
  Harbor version before bumping the pin; it passes on 0.31.0.
- An agent has two names. `AgentProfile.name` is tdb's (`tdb run --agent`,
  manifests, reports) and `harbor_name` is what Harbor calls the adapter the
  plugin class subclasses, which `result.json` records. They differ for
  OpenCode only: Harbor keeps its OpenCode 1.x adapter as `opencode` and
  names the OpenCode 2 one `opencode-v2`. `tdb report` maps the name back
  with `agents.name_from_harbor()`; do not rename the agent in tdb when
  Harbor renames an adapter.
- Harbor's grok-build adapter reinstalls the CLI at every setup regardless of
  the image, so preinstalling it does not help; it gets `setup_hosts` and
  the pin as Harbor's `version` kwarg. Closed-book settings Harbor cannot
  overwrite (`/etc/grok/requirements.toml`, `/etc/opencode/opencode.json`)
  belong in the image, and a test keeps them equal to the profile. Every
  profile sets Harbor's shared `disable_web_search` kwarg explicitly.
  Validate new kwargs with `harbor agent schema <name>`; Harbor rejects
  unknown kwargs.
- Harbor passes an agent the key of the model's provider. For a provider it
  has no mapping for (`Provider.harbor_credential = False`, OpenCode Go)
  `tdb run` must write `agents[].model_api_key_name`; without it Harbor
  falls back to the adapter's default key and hands the agent another
  provider's credential (a test in `tests/test_harbor_agents.py` checks
  every agent and provider).
- Separate verifiers do not get `tests/` uploaded, so `tests/Dockerfile` is
  `FROM` the shared image and copies `test.sh` and `rubrics.json` in.
- A task whose document links to figures has no `docker_image`: its
  `environment/Dockerfile` is `FROM` the shared image plus the figures at
  `/app/images`. Pins and `check_image` still use the shared image recorded in
  `tdb-build.json`. Never add anything from `tests/` to that build context.
- Harbor reads `reward` from `reward.json` as the headline metric; all values
  must be finite numbers.
- `tdb run` must never allow a host outside the host table (no
  `--allow-agent-host` or `--allow-environment-host`), add MCP servers, or
  allow an agent version different from the pin. The
  `agents[].extra_allowed_hosts` it writes repeat the agent-phase list of
  the task copies and nothing else: an explicit list is the only way to stop
  Harbor from adding the host of an inference endpoint it resolves from the
  host environment (`*_BASE_URL`). A test compares Harbor's network plan
  with the host table.
- Changing scoring rules requires bumping `SCORING_VERSION`. Changing the judge
  prompt changes `judge_prompt_sha256()`, which is recorded in every grade.
- A criterion is a requirement (`scoring: Add`) or a penalty
  (`scoring: Deduct`); `scoring.CREDIT` and `scoring.PENALTY` name the two
  values. A verdict is stored from the answer's side for both kinds (`pass`
  is good for the answer, `fail` is bad), so the judge prompt is the only
  place where a penalty reads differently and nothing after the judge
  inverts a verdict. Every criterion of a dataset is judged and scored: an
  unknown kind, or a question without an `Add` criterion, fails the import
  instead of being left out of a score.
- Judges follow one naming rule, documented in the `judge.py` docstring and
  `docs/articles/judge.md`: everything is named after the provider in
  `providers.PROVIDERS`. Judge models are `<provider>/<model>`, the backend
  name is the provider name, the class is `<Provider>Judge` (PascalCase of
  the kebab-case name), and the SDK extra is `judge-<provider>` (`judge`
  installs all). Tests enforce the rule, the extras, and the docs table; do
  not add a judge under another name or accept unprefixed judge models.
- `tdb calibrate` measures a judge on a calibration set
  (`data/calibration/`) through the grader's own `grade_question`, so a
  change to the judge prompt, contract, or voting is calibrated as it is
  graded. Its report describes judges, never agents: keep it out of
  `tdb report` and the leaderboard. Labels (`labels.json`) must never
  reach the judge (a test checks this). After changing the judge prompt,
  run the pilot set with a live judge and compare with the previous run;
  tune on `--split dev` and check `--split holdout` once at the end.
- Do not log API keys (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `XAI_API_KEY`,
  `OPENCODE_API_KEY`) or OAuth tokens; manifests record variable names only.

## Development Environment

- **Dependency Management:** Use `uv`. Local development should prefer
  `uv sync --dev` and `uv run ...`. `[tool.uv] exclude-newer = "7 days"`.
- **Python Pinning:** Pin workflows to the Python from `actions/setup-python`
  using `--python ... --no-python-downloads`.
- **Harbor:** the dev group pins `harbor==0.31.0` (the same version as the
  `harbor` extra) so the plugin in `harbor_agents.py` is type checked and
  tested against the adapters it subclasses; `uv run harbor` and
  `uv run tdb run` work from the dev environment. Do not add it as a core
  dependency. To check another Harbor version, install it in an isolated
  environment (for example `uv venv tmp/harbor-venv --python 3.12` and
  `uv pip install harbor==<version>` from outside the project directory, so
  `exclude-newer` does not apply) and run `pytest tests/test_harbor_agents.py`
  with that interpreter plus `tdb run` with `tmp/harbor-venv/bin` on `PATH`.
- **Docker/R tests:** tests needing R or Docker carry skip markers
  (`requires_rscript`, `requires_docker` in `tests/conftest.py`).

## Quality Gates

Before finishing a task, ensure the following checks pass:
```bash
uv run isort .
uv run ruff format
uv run ruff check
uv run mypy .
uv run pytest
uv run zensical build
```
*Note: Tools must skip `.venv`, `vendor`, and `deps-src` (configured in `pyproject.toml`).*

## Documentation Structure
- **Shell examples:** Keep multi-argument calls on multiple lines with `\`
  continuations, one positional argument or option/value pair per indented line.
  Keep the command and subcommands together on the first line.
  Check Bash blocks with `shfmt -ln bash` using its default tab indentation.
  Use `text` fences for CLI usage synopses with optional-argument notation.
- **Public Docs:** Managed with Zensical in `docs/`.
- **Vignettes:** Update `docs/articles/` for usage guides.
- **Reference:** Update `docs/reference/` and `zensical.toml` for API changes.
- `docs/index.md` and `docs/changelog.md` are synced from `README.md` and
  `CHANGELOG.md` by `docs/scripts/sync.sh`.
