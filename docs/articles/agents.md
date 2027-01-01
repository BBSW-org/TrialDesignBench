# Agents

`tdb run` launches agents through Harbor's
[preintegrated agents](https://docs.harborframework.com/core-concepts/agents/pre-integrated-agents).
Harbor supports more agents than TrialDesignBench allows. TrialDesignBench
supports an agent only when its web tools can be disabled, its network egress
can be limited to the model API, and Harbor writes an ATIF trajectory that the
grader can scan.

The tables on this page list the agents registered in
`trialdesignbench.agents.AGENTS`. `tdb run` rejects any unlisted agent.

## Supported agents

| Agent | Harness | Pinned version | Installed | `--model` providers | `--auth` |
| --- | --- | --- | --- | --- | --- |
| `claude-code` | [Claude Code](https://code.claude.com/docs) | 2.1.358 | In the image | `anthropic` | `api`, `subscription` |
| `codex` | [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) | 0.180.0 | In the image | `openai` | `api`, `subscription` |
| `grok-build` | [Grok Build](https://docs.x.ai/build/overview) | 1.0.116 | By Harbor at setup | `xai` | `api` |
| `opencode` | [OpenCode](https://opencode.ai/docs/) | 2.7.0 | In the image | `anthropic`, `openai`, `xai`, `opencode-go` | `api` |

Key details for the supported agents:

- `--model` always uses `<provider>/<model>`, such as
  `anthropic/claude-opus-5-6`, `openai/gpt-6.3-astra`, `xai/grok-4.7`, or
  `opencode-go/grok-4.7`. The provider determines the required API key and
  allowlisted API host, so `tdb run` rejects models from other providers.
- `tdb run` passes the pinned version to Harbor as the agent `version`. If you
  pass `--agent-version`, it must match the pin. Pins live in
  `trialdesignbench.environment.PINS` and appear as image labels.
- For agents installed in the image, Harbor skips its install step because the
  CLI is already present. For `grok-build`, Harbor's adapter reinstalls the CLI
  during each trial setup regardless of the image, so install hosts stay
  reachable during setup only (see [Network](#network)).
- `opencode` runs OpenCode 2 (the `@opencode/cli` package). Harbor keeps its
  OpenCode 1.x adapter as `opencode` and names the OpenCode 2 adapter
  `opencode-v2`, which each trial's `result.json` records. `tdb run --agent`,
  `tdb-run.json`, and `tdb report` all use `opencode`.
- `tdb run` launches every agent through a plugin class in
  `trialdesignbench.harbor_agents` (Harbor `import_path`
  `tdb_harbor_agents:ClaudeCode`, `Codex`, `GrokBuild`, or `OpenCode`). Each
  class subclasses Harbor's adapter to keep the instruction out of exec
  arguments, which Linux limits to 128 KiB (see
  [Run](run.md#instruction-delivery)).

Run a single agent, or repeat `--agent` and `--model` to run a matrix:

```bash
uv run tdb run \
	--tasks tmp/tasks \
	--agent opencode \
	--model anthropic/claude-haiku-5-5 \
	--effort medium

uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--agent grok-build \
	--model xai/grok-4.7
```

## Reasoning effort

Because reasoning effort strongly affects model performance, `tdb run` treats
it as a primary setting alongside `--agent` and `--model`. `tdb run` validates
`--effort <level>` before launch, maps it to the Harbor kwarg shown below, and
records it in `tdb-run.json` (`agents[].effort` and `agents[].kwargs`) and each
trial's `result.json`. `tdb report` groups results by agent, model, and effort,
keeping separate leaderboard rows for different levels of the same model.

| Agent | Harbor kwarg | Levels (lowest to highest) | Becomes |
| --- | --- | --- | --- |
| `claude-code` | `reasoning_effort` | `low`, `medium`, `high`, `xhigh`, `max` | `claude --effort <level>` |
| `codex` | `reasoning_effort` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `codex -c model_reasoning_effort=<level>` |
| `grok-build` | `reasoning_effort` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `grok --reasoning-effort <level>` |
| `opencode` | `reasoning_effort` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `opencode run --model <provider>/<model>#<level>` |

These levels match what Harbor 0.31.0 accepts (`harbor agent schema <name>`)
and what the pinned CLIs support. Individual models support a subset documented
by each provider, which `tdb run` cannot verify on the host. When a model does
not support a requested level, behavior differs by agent:

- `claude-code`: the CLI falls back to the highest supported level at or below
  the requested value (for example, `xhigh` runs as `high` on Opus 4.6).
  Unrecognized values are dropped with a warning and revert to the default, so
  `tdb run` rejects `none` and `minimal` for `claude-code`.
- `codex`: the CLI sends the level to the OpenAI API as `reasoning.effort`,
  which defines these seven values. Unsupported levels fail the request,
  causing the trial to error (scored 0 and listed by `tdb report`).
- `grok-build`: each model accepts only the levels in its menu (`grok-4.7`
  accepts `low`, `medium`, `high`, and `xhigh`). Reasoning cannot be disabled
  on `grok-4.x`.
- `opencode`: each level selects a *variant* in the model catalog bundled with
  the pinned CLI (`<provider>/<model>#<level>`). Available variants differ by
  model (for example, `opencode-go/grok-4.7` and `xai/grok-4.7` support `low`
  through `xhigh`; `opencode-go/kimi-k3.1-pro` supports `low`, `high`, and
  `max`). OpenCode fails at the first step with `Variant unavailable` for an
  unsupported level, causing the trial to error (scored 0 and listed by
  `tdb report`). Test an effort level on one task before starting a full run.

If you omit `--effort` (or pass `--effort default`), `tdb run` sets no kwarg
and each harness applies its default. Claude Code uses the
[model default](https://code.claude.com/docs/en/model-config#adjust-effort-level):
`medium` for Fable 5.2, Opus 5.5 and later, Sonnet 5.5 and later, and Haiku
5.5; `xhigh` for Opus 4.7; and `high` for other models that support effort.
Codex defaults to `medium`, Grok Build uses the model default (`high` on
`grok-4.x`), and OpenCode sends no effort value so the provider default
applies. Because defaults depend on the model and can change across CLI
releases, `tdb run` warns when an effort level is omitted, and `tdb report`
labels those runs `default`.

Pass `--effort` once to apply it to every agent, or once per `--agent` entry.
Use `default` for any entry that should keep the harness default. You can run
the same agent and model at multiple levels in one job:

```bash
uv run tdb run \
	--tasks tmp/tasks \
	--agent codex \
	--model openai/gpt-6.3-astra \
	--effort xhigh

uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--effort medium \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--effort max \
	--agent grok-build \
	--model xai/grok-4.7 \
	--effort default
```

Effort levels are not comparable across agents or providers. Compare levels
within a single agent and model, and report the level alongside every score.

## Authentication

Agent credentials and [judge](judge.md) credentials are independent. Agents
authenticate to their model provider as shown below, while the verifier's judge
needs the API key for its own provider (`ANTHROPIC_API_KEY` by default).

Harbor reads credentials from the environment of the shell that runs `tdb run`,
so you do not pass secrets on the command line. `tdb run` checks for required
environment variables or credential files before launching and exits with an
error if any are missing. `job.yaml` and `tdb-run.json` record only variable names; secret values are
never written to disk.

### API keys

`--auth api` is the default mode. Export the API key for each `--model`
provider:

| Provider | Variable | API host | Console |
| --- | --- | --- | --- |
| `anthropic` | `ANTHROPIC_API_KEY` | `api.anthropic.com` | [Claude Console](https://platform.claude.com/) |
| `openai` | `OPENAI_API_KEY` | `api.openai.com` | [OpenAI Platform](https://platform.openai.com/) |
| `xai` | `XAI_API_KEY` | `api.x.ai` | [xAI Console](https://console.x.ai/) |
| `opencode-go` | `OPENCODE_API_KEY` | `opencode.ai` | [OpenCode Console](https://opencode.ai/console) (Go subscription) |

```bash
export ANTHROPIC_API_KEY=... # agent (anthropic/ models) and default judge
export OPENAI_API_KEY=...    # codex, or opencode with openai/ models
export XAI_API_KEY=...       # grok-build, or opencode with xai/ models
export OPENCODE_API_KEY=...  # opencode with opencode-go/ models
uv run tdb run \
	--tasks tmp/tasks \
	--agent codex \
	--model openai/gpt-6.3-astra
```

When you run `claude-code` or `opencode` with an `anthropic/` model,
`ANTHROPIC_API_KEY` serves both the agent and the default judge (see
[Judge](judge.md#authentication)).

Harbor passes only the key for the model's provider to the agent. Because
Harbor lacks a built-in credential mapping for `opencode-go` and would fall
back to `OPENAI_API_KEY`, `tdb run` writes
`agents[].model_api_key_name: OPENCODE_API_KEY` in `job.yaml`. Harbor reads the
key value from the host environment at launch instead of reading it from disk.

When `OPENCODE_API_KEY` is set, OpenCode 2 loads workspace settings from
`opencode.ai` for that key's [Console](https://opencode.ai/console) workspace
at startup. Because workspace settings can add instructions, skills, or MCP
servers, keep your benchmark workspace empty. Workspace settings cannot
override the web tool denials stored in the image's system config (see
[Closed book settings](#closed-book-settings)).

Some OpenCode Go models, such as `beam-contributor`, train on request data. The
gateway rejects them with HTTP 400 unless workspace privacy settings permit
training endpoints. Keep that setting disabled for benchmark runs because
agents send source documents and the [judge](judge.md#opencode-go) sends hidden
rubrics. Choose models that do not train on request data, such as
`opencode-go/grok-4.7` or `opencode-go/kimi-k3.1-pro`.

### Subscriptions

Pass `--auth subscription` to use subscription login. Only `claude-code` and
`codex` support subscription authentication through Harbor, and subscription
runs default to one concurrent trial (`--n-concurrent 1`).

| Agent | Plans | Requires | `tdb run` sets |
| --- | --- | --- | --- |
| `claude-code` | Pro, Max, Team, Enterprise | `CLAUDE_CODE_OAUTH_TOKEN` | `CLAUDE_FORCE_OAUTH=1` |
| `codex` | ChatGPT Plus, Pro, Business, Enterprise | `~/.codex/auth.json`, or the path in `CODEX_AUTH_JSON_PATH` | `CODEX_FORCE_AUTH_JSON=1` |

For Claude Code, generate a one year OAuth token with `claude setup-token` and
export it. `CLAUDE_FORCE_OAUTH=1` tells Harbor to withhold `ANTHROPIC_API_KEY`
from the agent so that you can keep the key exported for the judge:

```bash
claude setup-token # prints a one year OAuth token
export CLAUDE_CODE_OAUTH_TOKEN=...
export ANTHROPIC_API_KEY=... # still required by the judge
uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--auth subscription
```

For Codex, sign in once with `codex login` (or `codex login --device-auth` on a
headless machine). Harbor copies `auth.json` into each trial and omits
`OPENAI_API_KEY` from the agent environment:

```bash
codex login                  # writes ~/.codex/auth.json
export ANTHROPIC_API_KEY=... # required by the judge
uv run tdb run \
	--tasks tmp/tasks \
	--agent codex \
	--model openai/gpt-6.3-astra \
	--auth subscription
```

## Closed book settings

`tdb run` applies these settings to every launched agent and records them in
`tdb-run.json` (`agents[].kwargs`, `env_keys`, and
`network_policy.disabled_tools`):

| Agent | Disabled web tools | Configuration |
| --- | --- | --- |
| `claude-code` | `WebSearch`, `WebFetch` | `--disallowedTools WebSearch,WebFetch`, native settings file with `permissions.deny`, and `DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` |
| `codex` | `web_search` | `web_search=disabled` |
| `grok-build` | `web_search`, `web_fetch` | `disable_web_search=true` and `[features] web_fetch = false` in the generated config, also pinned in `/etc/grok/requirements.toml` so user config cannot override them |
| `opencode` | `websearch`, `webfetch` | `permissions` denials (removing tools from the model's tool list) and `policies` denials on `tool.use` (blocking calls regardless of other rules), written both to Harbor's trial config and to `/etc/opencode/opencode.json` so user, project, and Console workspace config cannot override them. Also sets `OPENCODE_DISABLE_MODELS_FETCH` (use the bundled catalog) and `OPENCODE_DISABLE_CLAUDE_CODE` (ignore Claude Code prompts and skills) |

Every agent receives Harbor's `disable_web_search` kwarg, which maps to the
first control in each row; the remaining entries cover CLI specific options.
Harbor applies `disable_web_search` automatically under an allowlist, and
`tdb run` also sets it explicitly so the configuration does not rely on that
default. OpenCode 2 has no dedicated web fetch tool; models fetch URLs using
`fetch` inside a Code Mode script (the `execute` tool), which the `webfetch`
denials block.

`tdb run` adds no MCP servers. Hosted web tools bypass the container network
allowlist, so disabling them in the harness is required. The grader also scans
each trajectory for web tool calls (see [Grade](grade.md)). For details on
where each tool runs and how the probe runs confirmed it, see
[Closed book](closed-book.md#where-each-agents-web-tools-run).

## Network

Every task uses two allowlists (see [Environment](environment.md#network-policy)):

- `[agent]`, active during `agent.run()`: includes only the model API hosts for
  the agent and authentication mode.
- `[environment]`, active during agent setup and the healthcheck: includes the
  same hosts plus install hosts for agents that Harbor installs at setup.

| Agent | `--auth` | Agent phase | Setup adds | Status |
| --- | --- | --- | --- | --- |
| `claude-code` | `api` | `api.anthropic.com` | None | Verified by canary and smoke run |
| `claude-code` | `subscription` | `api.anthropic.com` | None | Unverified: add any OAuth refresh host shown by a smoke run |
| `codex` | `api` | `api.openai.com` | None | Verified by canary and smoke run |
| `codex` | `subscription` | `chatgpt.com`, `auth.openai.com` | None | Unverified |
| `grok-build` | `api` | `api.x.ai` | `archive.ubuntu.com`, `security.ubuntu.com`, `ports.ubuntu.com`, `x.ai` | Verified by canary and smoke run |
| `opencode` | `api` | Provider's API host | None | Verified by canary and smoke run for each provider |

`tdb run` prints a warning for unverified rows. Confirm them with
`tdb env check --canary --agent <name> [--provider <provider>]` and a smoke run
before relying on them. Verified rows were tested with Harbor 0.31.0 and the
pinned CLIs by running and grading one task plus the canary for each agent and
provider. `grok-build` setup needs Ubuntu mirrors because Harbor's adapter runs
`apt-get install ca-certificates`.

The agent phase allowlist matches this table regardless of host environment
variables. By default, Harbor adds the host of any inference endpoint it finds
in the environment (such as `*_BASE_URL`) unless the job specifies an explicit
host list. `tdb run` repeats the task copies' agent phase hosts in
`agents[].extra_allowed_hosts` in `job.yaml`, adding no extra hosts and
disabling that behavior. As a result, pointing an agent at another endpoint
fails at the egress proxy instead of reaching it.

## Unsupported agents

These Harbor agents were evaluated and rejected by `tdb run` for the reasons
listed below. Any other unlisted Harbor agent is rejected as unsupported.

| Agent | Reason |
| --- | --- |
| `antigravity-sdk` | Harbor's runner enables every Antigravity SDK tool, including hosted `search_web` and `read_url_content`, and exposes no option to disable them. |
| `antigravity-cli` | Harbor's adapter overwrites Antigravity CLI settings on every run and exposes no option to disable web search. |
| `kimi-code` | Harbor records no ATIF trajectory, so the grader cannot verify closed book execution and every trial scores 0. |
| `muse-code` | No ATIF trajectory (every trial scores 0), no documented switch to disable web tools, and no version pin in Harbor. |

For the probe evidence behind these decisions and the requirements to support
these agents later, see [Closed book](closed-book.md#relax-the-policy).

## Add or update an agent

All agent configuration lives in `src/trialdesignbench/agents.py`:

1. Inspect the agent's Harbor adapter (`harbor agent schema <name>` lists its
   kwargs). Check whether installation skips when the pinned version is
   present, which credentials it reads, which web tools it exposes and how to
   disable them, and whether Harbor writes an ATIF trajectory. Run the
   [probe](closed-book.md#probe-an-agent) to find which web tools run on the
   provider's servers and require a harness switch. Check how the adapter
   passes the instruction to the CLI, and add a subclass to
   `trialdesignbench.harbor_agents` (referenced by `harbor_class` on the
   profile) with a rewrite rule if the adapter still passes the instruction as
   an argument (checked by tests).
2. Add a version pin to `ImagePins`, a matching `ARG` and label in the
   Dockerfile (enforced by tests), and any closed book system configs the image
   needs.
3. Add an `AgentProfile` to `AGENTS` specifying providers, version pin,
   `preinstalled` or `setup_hosts`, an `Effort` definition (Harbor kwarg and
   accepted levels from `harbor agent schema <name>` and the CLI help),
   Harbor's adapter name (`harbor_name`), closed book `kwargs` (with
   `disable_web_search` first) and `env`, `disabled_tools`, and an optional
   `Subscription`. Add a new provider to `PROVIDERS` if required.
4. Update the tables on this page (tests check the supported, reasoning effort,
   and unsupported tables) and verify that `WEB_TOOL_NAMES` in `grade.py`
   includes the agent's disabled tools (also tested).
5. Run `tdb env check --canary --agent <name>` and a smoke run, then set
   `verified=True`.
