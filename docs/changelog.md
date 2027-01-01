# Changelog

## TrialDesignBench (development version)

### New features

- Give agents the figures of the source document. `tdb dataset import` and
  `tdb dataset attach-document` copy the figures a document links to as
  `./images/<file>`, and `tdb build` adds them to the agent environment at
  `/app/images`. Before, the links were dead and content shown only in a
  figure, such as a multiplicity graph, could not be answered. Tasks without
  figures are built as before, except for the new `metadata.n_figures` (#177).
- Add `tdb calibrate`, which measures a rubric judge before its scores are
  trusted. A calibration set holds questions, fixed answers that differ in
  one respect at a time, and the verdict reviewers expect for each criterion.
  The judge grades the answers exactly as `tdb grade` does and never sees the
  expected verdicts (#164, #183).

    - The report gives agreement, false acceptance, false rejection, unclear
      verdicts, failed judge calls, and verdicts that change between repeats,
      each with its denominator, overall and by scoring kind and split, and
      lists every disagreement with the judge's and the reviewers' rationale.
    - `--judge-model` may be repeated to compare judges on identical inputs,
      `--repeats` measures stability, and `--split dev|holdout` keeps answers
      aside for a check after prompt tuning. The report records the set
      digest, scoring version, judge model, prompt hash, SDK version, and
      vote setting.
    - Calibration results describe judges. They are written to their own
      files and never enter `tdb report`.
    - `data/calibration/pilot` is a first set: three synthetic questions with
      22 answers and 90 labelled criteria, covering a derivation, a date
      rule, and invented procedures that `Deduct` criteria penalize. Its
      labels are drafts until two reviewers have agreed on them, and every
      report says how many answers are in that state.

### Breaking changes

- `tdb dataset check` and `tdb build` now fail when a linked figure is missing.
  Pass `tdb build --allow-missing-figures` to build anyway (#177).
- `opencode` now runs OpenCode 2 (2.7.0, the `@opencode/cli` package; was
  OpenCode 1.19.6) through Harbor's `opencode-v2` adapter, and OpenCode 1.x
  is no longer supported. Rebuild the image and the tasks (`tdb env build`,
  `tdb build`); `tdb run` refuses an image built for the earlier pin
  (#171, #180).

    - The agent is still `opencode` for `tdb run --agent`, `tdb-run.json`,
      and `tdb report`. A trial's `result.json` records Harbor's name for
      the adapter, `opencode-v2`; reports map it back, so trials of earlier
      jobs stay on the same rows.
    - `--effort` selects a variant of the model
      (`<provider>/<model>#<level>`, Harbor kwarg `reasoning_effort`, was
      `variant`). A level the model does not define now fails the run
      (`Variant unavailable`) where OpenCode 1.x silently ignored it.
    - The CLI is preinstalled in the image. Harbor installs nothing at
      setup, so the setup allowlist no longer opens GitHub, `nodejs.org`,
      and the npm registry for OpenCode.
    - Web tools are denied with OpenCode 2 `permissions`, which remove them
      from the model's tool list, and `policies`, which block a call whatever
      allows it. Both are in the config Harbor writes for a trial and in a
      root-owned `/etc/opencode/opencode.json` in the image, which user,
      project, and Console workspace config cannot override. OpenCode 2 has
      no `webfetch` tool: the denies cover `fetch` in its Code Mode scripts.
    - OpenCode uses the model catalog bundled with the pinned CLI. The image
      no longer downloads a catalog when it is built, which makes the image
      reproducible from its pins; a model newer than the CLI needs a newer
      pin.
    - With an `opencode-go/` model, OpenCode 2 loads the configuration of the
      key's Console workspace at startup. Keep that workspace free of
      instructions, skills, and MCP servers for benchmark runs.
- `Deduct` criteria are scored as penalties (`scoring_version = "2"`, was
  `"1"`). Before, only `Add` criteria were scored and a `Deduct` criterion
  was left out with a warning, so a false claim next to a correct answer
  cost nothing. Scores of version 1 are not comparable: to keep an earlier
  job, rebuild the image and the tasks (`tdb env build`, `tdb build`) and
  regrade it with `tdb regrade` (#167, #170, #182).

    - A criterion is a requirement (`Add`) or a penalty (`Deduct`). The
      judge is told which and judges a penalty by whether the answer commits
      the error it describes. A verdict is read from the answer's side for
      both kinds: `pass` is good for the answer, `fail` is bad. The judge
      prompt changed, and with it the prompt hash recorded in every grade.
    - Question score = max(0, weight of passed requirements - weight of
      failed penalties) / weight of requirements. A penalty can only lower
      a score, `unclear` changes nothing, and a question score is never
      negative. An unanswered question fails its requirements and is not
      charged its penalties. The breakdown by rubric dimension applies the
      same rule to each question's criteria of a dimension.
    - `grade.json` has the new `rubric_penalty` (rubric score lost to
      penalties) and `questions[].penalty_weight`, and no
      `questions[].excluded_criteria`. `tdb grade` and `tdb report` show the
      penalty, and a penalty in `reward-details.json` has a negative weight.
      `schema_version` is `"2"`.
    - `tdb dataset import` fails on a `scoring` value other than `Add` or
      `Deduct`, where it used to import the criterion and leave it out of
      every score, and on a question without an `Add` criterion, which only
      `tdb dataset check` used to report. The Dataset article says how to
      write a `Deduct` criterion.
- `tdb report` stops with an error on a grade of another scoring version
  where it used to report it under the current one, and a trial without a
  readable `grade.json` is an errored trial where it used to take its score
  from `reward.json` (#182).

### Improvements

- The grader's closed-book scan covers subagent trajectories that Harbor
  embeds in the trajectory (`subagent_trajectories`, which Harbor 0.31.0
  writes for Codex subagents), to any depth. A violation in one names it in
  the new `network_violations[].subagent` field of `grade.json`, and an
  embedded trajectory that cannot be read is a grading `error` (#180).
- `tdb regrade` re-scores a job that was run with `--canary` with rebuilt
  tasks. Harbor needs a task for every trial, and built tasks have no canary
  task, so the command failed with "no matching task path". It now adds the
  canary task the job ran, from the task copies beside the job directory
  (#185).
- Support Python 3.15, and test it in CI. The `harbor` extra could not be
  installed on Python 3.15 before: litellm, which Harbor depends on, declared
  `Requires-Python: <3.15` until its 1.109.0 release. No code change was
  needed (#186).

### Documentation

- Revise documentation articles, `README.md`, `AGENTS.md`, docstrings, code
  comments, CLI help text, and console messages to remove LLM writing tics,
  align with the Google Developer Documentation Style Guide (sentence case
  headings, active voice, timeless phrasing, and standard US spelling), and
  reduce excessive hyphenation (#172).

### Maintenance

- Bump the pinned Harbor to 0.31.0 (was 0.23.0), the version with the
  `opencode-v2` adapter fixes this package needs (#180).

    - `job.yaml` follows Harbor's `JobConfig` schema version 2 (`n_samples`
      instead of the deprecated `n_attempts`; `tdb run --n-attempts` is
      unchanged).
    - Harbor now adds the host of an inference endpoint it resolves for an
      agent to the agent-phase allowlist, including one named by a
      `*_BASE_URL` variable in the shell that runs `tdb run`. `tdb run`
      switches that off by repeating the agent-phase list of the task copies
      as `agents[].extra_allowed_hosts`, so the allowlist stays exactly the
      documented host table and an agent pointed elsewhere still fails at
      the egress block.
    - Harbor now falls back to the default key of its OpenCode adapter,
      `OPENAI_API_KEY`, for a provider it cannot map. `tdb run` names the
      key variable of `opencode-go/` models in `agents[].model_api_key_name`,
      so the agent receives `OPENCODE_API_KEY` and no key of another
      provider.
    - Harbor's adapters for Claude Code, Codex CLI, and OpenCode deliver the
      instruction through an uploaded file themselves. The plugin classes
      for these agents now only guard that; the class for Grok Build still
      rewrites `grok --single '<instruction>'` to `grok --prompt-file`.
    - Every agent gets Harbor's shared `disable_web_search` kwarg, which
      replaces `disallowed_tools` for Claude Code and `web_search` for Codex
      with the same effect on the CLI.
    - Harbor's egress control now answers DNS for allowlisted hostnames
      only, which closes the DNS channel documented as a residual in
      the Closed book article.
    - The API host lists of Codex, Grok Build, and OpenCode (every provider)
      are verified by the network canary and a smoke run, so `tdb run` no
      longer warns about them.
- The OpenCode Go judge calls the gateway at its documented base URL,
  `https://opencode.ai/inference/go/openai/v1` (was
  `https://opencode.ai/zen/go/v1`, which OpenCode no longer documents). The
  host, and therefore the verifier allowlist, is still `opencode.ai`. The
  gateway now serves every text model over Chat Completions, including the
  GPT, Grok, and Muse families that once required the Responses API, so the
  judge's one-time protocol switch is only a fallback (#179).
- Update the default judge models to `anthropic/claude-opus-5-6` (was
  `anthropic/claude-opus-5-5`) and `openai/gpt-6.3-astra` (was
  `openai/gpt-6-astra`), and refresh model examples and Claude Code effort
  defaults across documentation and tests (#176).

## trialdesignbench 1.7.3

### Maintenance

- Bump the pinned Claude Code to 2.1.358 (was 2.1.322), Codex CLI to
  0.180.0 (was 0.167.1), Grok Build to 1.0.116 (was 1.0.77), OpenCode to
  1.19.6 (was 1.19.5), and uv to 0.14.0 (was 0.13.7). Refresh the Python
  dependency lockfile (#159, #174).

## trialdesignbench 1.7.2

### Maintenance

- Bump the pinned Claude Code to 2.1.322 (was 2.1.316), Codex CLI to
  0.167.1 (was 0.166.0), Grok Build to 1.0.77 (was 1.0.70), and uv to
  0.13.7 (was 0.13.6) (#154).
- Update the documented Claude Code reasoning effort defaults, including
  Fable 5.2 (#154).

## trialdesignbench 1.7.1

### Maintenance

- Bump the pinned Claude Code to 2.1.316 (was 2.1.295), Codex CLI to
  0.166.0 (was 0.162.0), Grok Build to 1.0.70 (was 1.0.50), OpenCode to
  1.19.5 (was 1.18.35), and uv to 0.13.6 (was 0.12.24). Update the local
  Python pin to 3.14.10 (was 3.14.8) and refresh the Python dependency
  lockfile (#149).

## trialdesignbench 1.7.0

### Bug fixes

- Fix trials dying before the agent starts when the instruction is large
  (`OSError: [Errno 7] Argument list too long: 'docker'`). Harbor's adapters
  for all four supported agents hand the rendered instruction to the CLI
  through one `docker compose exec` argument or environment variable, and
  Linux caps a single argument or environment string at 128 KiB
  (`MAX_ARG_STRLEN`), so a protocol or SAP of a few hundred kilobytes could
  not be run at all. `tdb run` now launches every agent through the Harbor
  plugin `trialdesignbench.harbor_agents` (`import_path` in `job.yaml`):
  subclasses of Harbor's adapters that upload the instruction into the
  container and make the CLI read it from there (a shell variable piped
  into `claude --print`, stdin for `codex exec -- -` and `opencode run`,
  `grok --prompt-file`), byte for byte and unchanged in every other respect.
  Harbor 0.23.0 and 0.24.0 share the limitation; the plugin works with both
  (#145).

### Improvements

- `tdb run` copies the plugin beside the task copies
  (`<job>.tasks/harbor-plugin/tdb_harbor_agents.py`), runs `harbor` with
  that directory on `PYTHONPATH`, and records the copy's digest in
  `tdb-run.json` (`harbor_plugin`) and each agent's `import_path`
  (`agents[].import_path`). The printed command shows the `PYTHONPATH` so a
  job can be replayed by hand (#145).
- The dev dependency group pins Harbor, so the plugin is type checked and
  tested against the adapters it subclasses (#145).

## trialdesignbench 1.6.1

### Maintenance

- Bump the pinned Claude Code to 2.1.295 (was 2.1.294), Codex CLI to
  0.162.0 (was 0.161.0), Grok Build to 1.0.50 (was 1.0.46), and uv to
  0.12.24 (was 0.12.23) (#141).

## trialdesignbench 1.6.0

### Bug fixes

- Clarify the default prompt's `output.json` format: `output` must be
  the array of question blocks, without the `prompt` wrapper. Include an
  explicit example to prevent extra nesting that fails the grader's
  structure check and zeroes the reward (#137).

### Improvements

- Support Claude Haiku 5.5 as a selectable Anthropic judge by omitting sampling
  parameters for the `claude-haiku` family, matching the existing Opus and
  Sonnet policy. Haiku 4.5 also uses API defaults instead of `temperature=0` (#138).

### Maintenance

- Bump the pinned Claude Code to 2.1.294 (was 2.1.292), including Haiku 5.5
  support introduced in 2.1.293 (#138).

## trialdesignbench 1.5.1

### Maintenance

- Bump the pinned Claude Code to 2.1.292 (was 2.1.287), Codex CLI to
  0.161.0 (was 0.160.0), OpenCode to 1.18.35 (was 1.18.34), and uv to
  0.12.23 (was 0.12.22) (#133).

## trialdesignbench 1.5.0

### Breaking changes

- Judge models are always `<provider>/<model>`, like `--model` for agents.
  The default judge model is now `anthropic/claude-opus-5-5`, and a bare
  Anthropic id such as `claude-opus-5-5` is refused by
  `tdb build --judge-model`, `tdb grade --judge-model`, and
  `TDB_JUDGE_MODEL`; rebuild tasks that were built with one (#127).
- The `judge` extra now installs the SDKs of every rubric judge, which the
  shared image uses. Install `judge-anthropic` for the Anthropic SDK alone
  (#127).

### New features

- Add an OpenAI judge and an xAI judge, so every supported agent harness has
  a rubric judge from the same model provider (#127).

    `tdb build --judge-model openai/<id>` selects `OpenaiJudge`, which
    grades with the OpenAI Responses API through the official `openai`
    package (extra `judge-openai`, `OPENAI_API_KEY`, `api.openai.com`);
    `xai/<id>` selects `XaiJudge`, which grades through the official
    `xai-sdk` over gRPC (extra `judge-xai`, `XAI_API_KEY`, `api.x.ai`).
    Both use the same prompt, structured JSON output, voting, retries, and
    judge log as the existing judges.

### Improvements

- One deterministic rule names everything about a judge after its model
  provider: the `<provider>/` model prefix, the `--judge` backend name, the
  class name (`<Provider>Judge`, so `AnthropicJudge`, `OpenaiJudge`,
  `XaiJudge`, `OpencodeGoJudge`), the `judge-<provider>` extra, and the API
  key and host. Providers move to the new `trialdesignbench.providers`
  module, shared by agents and judges, and tests enforce the rule, the
  extras, and the Judge article (#127).
- Change the default OpenCode Go judge model to `opencode-go/grok-4.7`. The
  previous default, `muse-spark-1.3-contributor`, trains on request data,
  and the gateway refuses it unless a workspace privacy setting allows such
  models, which a judge that sees hidden rubrics must not rely on. The Judge
  and Agents articles document the caveat (#127).

### Maintenance

- Report the latest uv version alongside agent releases in
  `scripts/latest_agent_versions.py` (#125).
- Bump the pinned Claude Code to 2.1.287 (was 2.1.286), Codex CLI to
  0.160.0 (was 0.159.3), and uv to 0.12.22 (was 0.12.21) (#126).

## trialdesignbench 1.4.0

### New features

- Support the OpenCode Go gateway as a model provider for the `opencode`
  agent (`--model opencode-go/<id>` with `OPENCODE_API_KEY`) and as a rubric
  judge backend (#120).

    `tdb build --judge-model opencode-go/<id>` selects `OpencodeGoJudge`,
    which grades over the gateway's Chat Completions or Responses API with
    the same prompt, voting, and retries as `AnthropicJudge`.

    The judge model selects the backend everywhere, and each task records
    only that backend's key and host for the verifier.

### Maintenance

- Bump the pinned Claude Code to 2.1.286 (was 2.1.285), Codex CLI to
  0.159.3 (was 0.159.1), Grok Build to 1.0.46 (was 1.0.44), and OpenCode
  to 1.18.34 (was 1.18.33) (#121).

## trialdesignbench 1.3.2

### Maintenance

- Bump the pinned Claude Code to 2.1.285 (was 2.1.284), Codex CLI to
  0.159.1 (was 0.158.0), and Grok Build to 1.0.44 (was 1.0.41).
  Update the Docker image bundled dependency versions: uv 0.12.21 (#116).

## trialdesignbench 1.3.1

### Improvements

- Move the dataset sync script documentation into the script's docstring,
  and declare the script's dependencies as inline script metadata so
  `uv run scripts/sync_dataset.py` installs them directly (#111).

### Maintenance

- Enable stricter Ruff linting rules and resolve existing violations,
  including explicit length checks for paired `zip()` inputs (#114).

### Documentation

- Improve README content structure and organization (#112).

## trialdesignbench 1.3.0

### Breaking changes

- Require Python >= 3.12, and drop support for Python 3.10 and 3.11 (#105).

### Maintenance

- Update the Docker image bundled dependency versions: uv 0.12.20 (#106).

## trialdesignbench 1.2.3

### Maintenance

- Bump the pinned Grok Build to 1.0.41 (was 1.0.40) (#102).

## trialdesignbench 1.2.2

### Improvements

- Omit judge sampling parameters for the generic `claude-fable`,
  `claude-mythos`, `claude-opus`, and `claude-sonnet` families so newer
  model versions need no prefix updates. Older models in these families
  also use API defaults instead of `temperature=0` (#93).
- Bump the pinned Codex CLI to 0.158.0 (was 0.157.1) and OpenCode to
  1.18.33 (was 1.18.32) (#96). Bump the pinned Claude Code to 2.1.284
  (was 2.1.283) (#99).

## trialdesignbench 1.2.1

### Documentation

- Format shell examples and update model references (#89).
- Redesign logo and favicon as a generated hex sticker (#90).

## trialdesignbench 1.2.0

### New features

- `tdb run --effort <level>` sets the model's reasoning effort as a
  first-class setting next to `--agent` and `--model` (#84).

    The level is checked against what each agent accepts before launch
    (Claude Code and OpenCode silently ignore levels they do not know),
    mapped to the agent's Harbor kwarg (`reasoning_effort`; `variant`
    for `opencode`), recorded in `tdb-run.json` (`agents[].effort`),
    and read back by `tdb report`, which now groups results by
    agent × model × effort and shows the level in the leaderboard.

    `--effort` is given once for all agents or once per `--agent`
    (`default` keeps the harness default), and the same agent and model
    may run at several levels in one job.

    Without `--effort`, `tdb run` warns that the harness default depends on
    the model and CLI version. The new `trialdesignbench.agents.Effort` record
    documents each agent's kwarg and levels; the Agents article lists them
    with each CLI's behavior.

### Maintenance

- Update the Docker image bundled dependency versions:
  R 4.6.1, uv 0.12.19, Node 24.21.0 (#82).

### Documentation

- Add a new article about closed book runs (#83).

    It documents how Harbor's egress control works and what it cannot stop,
    probe results showing which agent web tools run on the provider's servers
    and which the allowlist already blocks, provider-side controls,
    alternatives considered, what relaxing the prevented or refused policy
    would require, and a reusable probe task. The Environment, Agents, Grade,
    Run, and Usage articles now all link to it.

## trialdesignbench 1.1.0

### New features

- `tdb run` supports Grok Build 1.0.40 (`grok-build`, `xai/` models) and
  OpenCode 1.18.32 (`opencode`, `anthropic/`, `openai/`, and `xai/` models)
  besides Claude Code and Codex CLI, with per-provider API key checks and
  closed-book settings that remove their web search and URL fetch tools.
- New `trialdesignbench.agents` module: the single list of supported agents
  (providers, credentials, hosts, pins, closed-book kwargs and env) and of
  refused agents with the reason. `tdb run` refuses `antigravity-sdk` and
  `antigravity-cli` (web tools cannot be disabled through Harbor),
  `kimi-code` and `muse-code` (no ATIF trajectory), and any other unlisted
  Harbor agent.
- Two-phase network allowlists: `task.toml` now has an `[agent]` allowlist
  (model API hosts, applied during `agent.run()`) and an `[environment]`
  baseline (applied during agent setup), so agents that Harbor installs at
  setup can reach their install hosts only then. Tasks built by 1.0.0 must be
  rebuilt with `tdb build`.
- The network canary follows the two phases. `tdb env check --canary` also
  probes the agent phase with Harbor's `oracle` agent and requires the
  install hosts to be blocked there; its new `--provider` option picks the
  model API for agents with several providers.

### Improvements

- Bump the pinned Claude Code to 2.1.283 (was 2.1.277) and Codex CLI to
  0.157.1 (was 0.155.1), so their latest supported models can run.
- `--model` must be `<provider>/<model>` with a provider the agent supports,
  so the allowlisted API host always matches the model.
- The environment image adds a root-owned `/etc/grok/requirements.toml`
  that pins Grok Build's web search and URL fetch off, pre-seeds OpenCode's
  plugin package, bundles OpenCode's model catalog, and labels every agent
  pin, which `tdb run` checks against the image.
- `tdb-run.json` records the setup allowlist and each agent's setup hosts;
  the host table version is now 2.

### Bug fixes

- `tdb env check` now fails when a tool is missing from the image.
  `check_env.sh` printed `MISSING` but still exited 0.

### Documentation

- Add new Agents article: supported and refused agents, explicit credential
  setup for each agent and auth mode, closed-book settings, network hosts,
  and how to add an agent. The Gemini CLI caveat is replaced by the
  Antigravity one.
- Add new Judge article (model, `ANTHROPIC_API_KEY`, network), separate from
  agent usage.

## trialdesignbench 1.0.0

This release replaces the Mathpix/Codex ingestion pipeline with an
evaluation framework that uses Harbor as its execution backend. It is a
breaking change: the `init`, `configure`, and `convert` commands, workspace
`.env` handling, and the `mathpix`, `pipeline`, `prompt`, `codex`, `config`,
`status`, and `models` modules are removed.

### New features

- Canonical, versioned dataset: `tdb dataset import` turns curated intake JSON
  into per-task `task.json` (agent-visible), `document.md`, and hidden
  `rubrics.json` with digests. `tdb dataset check` fails loudly on missing
  documents or tampering; `tdb dataset attach-document` adds documents later.
- Harbor task materialization with `tdb build`: instruction preamble from the
  packaged prompt template, separate verifier container, hidden rubrics,
  `allowlist` networking, and a `tdb-build.json` provenance manifest.
- Decoupled grader, `tdb grade`: deterministic checks on `output.json`,
  `Rscript output.R`, numeric formatting, and a trajectory scan for network
  use, plus rubric judging with an Anthropic structured-output judge
  (majority voting with `--judge-votes`). Errors are explicit statuses and
  zero the reward. Writes `grade.json`, `reward.json`, `reward-details.json`,
  Rscript logs, and raw judge exchanges.
- Versioned scoring rules (`scoring_version = "1"`): importance weights
  High 3, Medium 2, Low 1; non-`Add` criteria are recorded and excluded.
- `tdb run` generates a Harbor `job.yaml`, validates `api` or `subscription`
  credentials, disables server-side web tools, fills per-agent network
  allowlists, supports agent/model matrices, and records a `tdb-run.json`
  manifest. `tdb regrade` wraps `harbor job regrade`.
- `tdb report` aggregates Harbor jobs and standalone grade directories into a
  leaderboard with per-task attempt statistics, breakdowns, and token and cost
  totals. Missing or errored tasks count as 0.
- Shared pinned Docker image (`tdb env build`, `tdb env check`) with R, a
  dated CRAN snapshot, pinned agent CLIs, the pharma skills, and the grader,
  plus a network canary (`--canary`) that proves the egress policy.

### Maintenance

- Drop the `openai-codex` git dependency and the Linux CI workarounds for it.
- Add optional extras `judge` (Anthropic SDK) and `harbor` (Python 3.12+).
- Set `[tool.uv] exclude-newer = "7 days"` for supply chain hygiene.
- Add a CI workflow that builds the environment image when it changes and
  on a weekly schedule.
- Replace hatchling with `uv_build` as the build backend.
  Ignore the `data/` directory in source and wheel builds.
  Use PEP 639 recommended `license` field in `pyproject.toml` (#73).

## trialdesignbench 0.2.2

### Improvements

- Add Rich-powered status output to `tdb convert` and `tdb run`, showing
  Mathpix upload, polling, download, artifact writing, prompt creation, Codex
  execution, and final artifact locations (#27).
- Stream supported Codex Python SDK turn events to the console during local
  design reproduction, including plan updates, commands, tool calls, file
  changes, final response completion, and token usage (#27).

## trialdesignbench 0.2.1

### Improvements

- Reuse existing non-empty Mathpix Markdown and metadata artifacts by default
  during `convert` and `run`, with `--force` available when a fresh Mathpix
  conversion is required (#14).
- Add `--http-timeout` to `convert` and `run` so large PDF uploads and other
  Mathpix HTTP requests can use a longer per-request timeout (#14).
- Make workspace `.env` configuration authoritative over shell environment
  variables, matching the documented workspace-scoped configuration behavior (#14).
- Write the run summary even when the Codex execution step fails, and
  avoid writing `prompt.md` before the local Codex runtime is importable (#14).

## trialdesignbench 0.2.0

### New features

- Implement a baseline approach for workflow for SAP/protocol PDF ingestion
  using Mathpix and design reproduction using local Codex runs (#10).

## trialdesignbench 0.1.0

### New features

- First version.
