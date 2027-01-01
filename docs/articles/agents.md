# Agents

`tdb run` launches agents through Harbor's
[pre-integrated agents](https://docs.harborframework.com/core-concepts/agents/pre-integrated-agents). Harbor
can run many more agents than TrialDesignBench accepts: an agent is supported
only when it can run closed book, meaning that its web tools can be turned
off, its network egress can be limited to the model API, and Harbor records
an ATIF trajectory that the grader can scan.

The tables below mirror the single list in the code,
`trialdesignbench.agents.AGENTS` (a test keeps them in sync); `tdb run`
refuses any other agent.

## Supported agents

| Agent | Harness | Pinned version | Installed | `--model` providers | `--auth` |
| --- | --- | --- | --- | --- | --- |
| `claude-code` | [Claude Code](https://code.claude.com/docs) | 2.1.358 | in the image | `anthropic` | `api`, `subscription` |
| `codex` | [Codex CLI](https://learn.chatgpt.com/docs/codex/cli) | 0.180.0 | in the image | `openai` | `api`, `subscription` |
| `grok-build` | [Grok Build](https://docs.x.ai/build/overview) | 1.0.116 | by Harbor at setup | `xai` | `api` |
| `opencode` | [OpenCode](https://opencode.ai/docs/) | 2.7.0 | in the image | `anthropic`, `openai`, `xai`, `opencode-go` | `api` |

- `--model` is always `<provider>/<model>`, for example
  `anthropic/claude-opus-5-6`, `openai/gpt-6.3-astra`, `xai/grok-4.7`, or
  `opencode-go/grok-4.7`.
  The provider decides which API key is required and which API host is
  allowlisted, so a model from any other provider is refused.
- The pinned version is passed to Harbor as the agent `version`;
  `--agent-version` may only repeat it. Pins live in
  `trialdesignbench.environment.PINS` and are recorded as image labels.
- *In the image*: the CLI is preinstalled in the shared image, so Harbor skips
  its install step. *By Harbor at setup*: Harbor's adapter reinstalls the CLI
  at every trial setup no matter what the image contains, so a few install
  hosts are reachable during setup only (see [Network](#network)).
- `opencode` is OpenCode 2 (the `@opencode/cli` package). Harbor keeps its
  adapter for OpenCode 1.x under the name `opencode` and calls the one for
  OpenCode 2 `opencode-v2`, which is the name a trial's `result.json`
  records; `tdb run --agent`, `tdb-run.json`, and `tdb report` say
  `opencode`.
- `tdb run` launches each agent through a class in
  `trialdesignbench.harbor_agents` (Harbor `import_path`
  `tdb_harbor_agents:ClaudeCode`, `Codex`, `GrokBuild`, `OpenCode`): Harbor's
  own adapter with the instruction kept off exec arguments, which Linux
  caps at 128 KiB. See [Run](run.md#how-the-instruction-reaches-the-agent).

Run one agent, or a matrix by repeating the pair:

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

Reasoning effort changes a model's capability as much as the model choice
does, so `tdb run` treats it as a first-class setting next to `--agent` and
`--model`. `--effort <level>` is checked before launch, becomes the
agent-specific Harbor kwarg below, and is recorded in `tdb-run.json`
(`agents[].effort`, and in `agents[].kwargs`) and in each trial's
`result.json`. `tdb report` groups results by agent × model × effort, so the
same model at two levels never shares a leaderboard row.

| Agent | Harbor kwarg | Levels (lowest to highest) | Becomes |
| --- | --- | --- | --- |
| `claude-code` | `reasoning_effort` | `low`, `medium`, `high`, `xhigh`, `max` | `claude --effort <level>` |
| `codex` | `reasoning_effort` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `codex -c model_reasoning_effort=<level>` |
| `grok-build` | `reasoning_effort` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `grok --reasoning-effort <level>` |
| `opencode` | `reasoning_effort` | `none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max` | `opencode run --model <provider>/<model>#<level>` |

The levels are those Harbor 0.31.0 accepts for the kwarg (`harbor agent
schema <name>`), confirmed against the pinned CLIs. Each model supports a
subset, which the provider documents and which changes with new models;
`tdb run` cannot check that on the host. What happens with a level the model
lacks differs by agent:

- `claude-code`: the CLI runs the highest supported level at or below the
  requested one (for example `xhigh` runs as `high` on Opus 4.6). A value the
  CLI does not know is dropped with a warning and the default applies, which
  is why `tdb run` refuses `none` and `minimal` here.
- `codex`: the level is sent to the OpenAI API as `reasoning.effort`, which
  enumerates exactly these seven values. A level the model does not support
  fails the request, so the trial errors (scored 0 and listed by `tdb report`).
- `grok-build`: a model accepts only the levels its menu advertises
  (`grok-4.7`: `low`, `medium`, `high`, `xhigh`); reasoning cannot be turned
  off on `grok-4.x`.
- `opencode`: a level is a *variant* of the model in the catalog bundled with
  the pinned CLI, selected as `<provider>/<model>#<level>`. Models differ in
  the variants they define (for example `opencode-go/grok-4.7` and
  `xai/grok-4.7`: `low` to `xhigh`; `opencode-go/kimi-k3.1-pro`: `low`, `high`,
  `max`). OpenCode fails the run at its first step with `Variant unavailable`
  for a level the model lacks, so the trial errors (scored 0 and listed by
  `tdb report`); try the level on one task before a large run.

Without `--effort` (or with `--effort default`) no kwarg is set and each
harness applies its own default. Claude Code uses the
[model's default](https://code.claude.com/docs/en/model-config#adjust-effort-level):
`medium` for Fable 5.2, Opus 5.5 and later, Sonnet 5.5 and later, and Haiku
5.5; `xhigh` for Opus 4.7; `high` for other models that support effort. Codex
uses `medium`, Grok Build uses the model's default (`high` on `grok-4.x`),
and OpenCode sends no effort, so the provider default applies. These defaults
depend on the model and change between CLI versions, so `tdb run` warns when
an agent runs without an explicit level, and `tdb report` labels such runs
`default`.

`--effort` is given once for every agent, or once per `--agent`; `default`
is the placeholder for an agent that keeps the harness default. The same
agent and model may appear at several levels in one job:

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

Levels are not comparable across agents or providers. Compare levels within
one agent and model, and report the level with every result.

## Authentication

Agent credentials and the [judge](judge.md) credential are separate
concerns. Agents authenticate to their own model API as described here; the
verifier's judge needs the key of its own provider (`ANTHROPIC_API_KEY` by
default), whichever agent runs.

Credentials are read from the environment of the shell that runs `tdb run`.
Harbor's adapters pick them up from there, so nothing is passed on the
command line. `tdb run` checks that the required variables or files exist
before launching and fails otherwise. Secret values are never written to
`job.yaml` or `tdb-run.json`; only variable names are recorded.

### API keys (`--auth api`, the default)

Export the key for the provider of each `--model`:

| Provider | Variable | API host | Keys from |
| --- | --- | --- | --- |
| `anthropic` | `ANTHROPIC_API_KEY` | `api.anthropic.com` | [Claude Console](https://platform.claude.com/) |
| `openai` | `OPENAI_API_KEY` | `api.openai.com` | [OpenAI Platform](https://platform.openai.com/) |
| `xai` | `XAI_API_KEY` | `api.x.ai` | [xAI Console](https://console.x.ai/) |
| `opencode-go` | `OPENCODE_API_KEY` | `opencode.ai` | [OpenCode Console](https://opencode.ai/console) (Go subscription) |

```bash
export ANTHROPIC_API_KEY=... # agent (anthropic/ models) and the default judge
export OPENAI_API_KEY=...    # codex, or opencode with openai/ models
export XAI_API_KEY=...       # grok-build, or opencode with xai/ models
export OPENCODE_API_KEY=...  # opencode with opencode-go/ models
uv run tdb run \
	--tasks tmp/tasks \
	--agent codex \
	--model openai/gpt-6.3-astra
```

With `claude-code`, or `opencode` with an `anthropic/` model, the same
`ANTHROPIC_API_KEY` serves the agent and the default judge (see
[Judge](judge.md#authentication)).

Harbor's adapters pass the key of the model's provider to the agent and no
other. Harbor has no credential mapping for `opencode-go` and would fall
back to the default key of its OpenCode adapter, `OPENAI_API_KEY`, so
`tdb run` names the variable for that provider in `job.yaml`
(`agents[].model_api_key_name: OPENCODE_API_KEY`). Harbor reads the value
from the host environment at launch, so it is still never written.

With `OPENCODE_API_KEY` set, OpenCode 2 also loads the configuration of the
key's [Console](https://opencode.ai/console) workspace from `opencode.ai` at
startup. That configuration can add instructions, skills, and MCP servers,
so keep the workspace of a benchmark key free of them; it cannot lift the
web tool denies, which the image holds in a layer that outranks it (see
[Closed-book settings](#closed-book-settings)).

Some OpenCode Go models, for example `beam-contributor`, train on
request data, and the gateway refuses them with HTTP 400 unless the
workspace's privacy settings allow such endpoints. Leave that setting off
for benchmark runs: an agent sends the trial document and a
[judge](judge.md#opencode-go) sends the hidden rubrics. Use a model the
gateway serves without it, such as `opencode-go/grok-4.7` or
`opencode-go/kimi-k3.1-pro`.

### Subscriptions (`--auth subscription`)

Only `claude-code` and `codex` support subscription login through Harbor.
Subscription runs default to one concurrent trial (`--n-concurrent 1`).

| Agent | Plans | Requires | `tdb run` sets |
| --- | --- | --- | --- |
| `claude-code` | Pro, Max, Team, Enterprise | `CLAUDE_CODE_OAUTH_TOKEN` | `CLAUDE_FORCE_OAUTH=1` |
| `codex` | ChatGPT Plus, Pro, Business, Enterprise | `~/.codex/auth.json`, or a file named by `CODEX_AUTH_JSON_PATH` | `CODEX_FORCE_AUTH_JSON=1` |

Claude Code: create a long-lived token with `claude setup-token` and export
it. `CLAUDE_FORCE_OAUTH=1` makes Harbor drop `ANTHROPIC_API_KEY` from the
agent, so the key can stay exported for the judge.

```bash
claude setup-token # prints a one-year OAuth token
export CLAUDE_CODE_OAUTH_TOKEN=...
export ANTHROPIC_API_KEY=... # still required by the judge
uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--auth subscription
```

Codex: sign in once with `codex login` (or `codex login --device-auth` on a
headless machine). Harbor uploads that `auth.json` into each trial and does
not set `OPENAI_API_KEY` for the agent.

```bash
codex login                  # writes ~/.codex/auth.json
export ANTHROPIC_API_KEY=... # required by the judge
uv run tdb run \
	--tasks tmp/tasks \
	--agent codex \
	--model openai/gpt-6.3-astra \
	--auth subscription
```

## Closed-book settings

`tdb run` adds these settings to every agent it launches. They are
recorded in `tdb-run.json` (`agents[].kwargs`, `env_keys`, and
`network_policy.disabled_tools`).

| Agent | Web tools disabled | How |
| --- | --- | --- |
| `claude-code` | `WebSearch`, `WebFetch` | `--disallowedTools WebSearch,WebFetch` plus a native settings file with `permissions.deny`; `DISABLE_TELEMETRY`, `DISABLE_ERROR_REPORTING`, `CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC` |
| `codex` | `web_search` | `web_search=disabled` |
| `grok-build` | `web_search`, `web_fetch` | `disable_web_search=true` and `[features] web_fetch = false` in the generated config, both also pinned in the image's `/etc/grok/requirements.toml`, which user config cannot override |
| `opencode` | `websearch`, `webfetch` | `permissions` denies, which remove the tools from the model's list, and `policies` denies on `tool.use`, which block a call whatever allows it; both are in the config Harbor writes for the trial and in the image's `/etc/opencode/opencode.json`, the system config that no user, project, or Console workspace config can override. `OPENCODE_DISABLE_MODELS_FETCH` (the catalog bundled with the CLI is used) and `OPENCODE_DISABLE_CLAUDE_CODE` (no Claude Code prompts or skills are read) |

Every agent gets Harbor's shared `disable_web_search` kwarg, which Harbor
turns into the first setting of each row; the rest is what only that CLI
understands. Harbor would apply the same kwarg by itself to any agent under
an allowlist, and `tdb run` sets it explicitly so the result does not depend
on that rule. OpenCode 2 has no web fetch tool: the model fetches a URL with
`fetch` inside a Code Mode script (the `execute` tool), and the `webfetch`
denies cover exactly that.

No MCP servers are ever added. Provider-side web tools never touch the
container network, which is why disabling them in the harness matters; the
grader additionally scans each trajectory for web tool calls (see
[Grade](grade.md)). Which of each agent's tools run provider-side, and the
probe runs that established it, are documented in
[Closed book](closed-book.md#where-each-agents-web-tools-run).

## Network

Every task has two allowlists (see [Environment](environment.md#network-policy-closed-book)):

- `[agent]`, during `agent.run()`: only the model API hosts of the agent and
  auth mode.
- `[environment]`, during agent setup and the healthcheck: the same hosts plus
  the install hosts of agents that Harbor installs at setup.

| Agent | `--auth` | Agent phase | Setup adds | Status |
| --- | --- | --- | --- | --- |
| `claude-code` | `api` | `api.anthropic.com` | nothing | verified by canary and a smoke run |
| `claude-code` | `subscription` | `api.anthropic.com` | nothing | unverified: add any OAuth refresh host a smoke run shows |
| `codex` | `api` | `api.openai.com` | nothing | verified by canary and a smoke run |
| `codex` | `subscription` | `chatgpt.com`, `auth.openai.com` | nothing | unverified |
| `grok-build` | `api` | `api.x.ai` | `archive.ubuntu.com`, `security.ubuntu.com`, `ports.ubuntu.com`, `x.ai` | verified by canary and a smoke run |
| `opencode` | `api` | the provider's API host | nothing | verified by canary and a smoke run with a model of each provider |

Entries not verified by a smoke run make `tdb run` print a warning. Confirm
them with `tdb env check --canary --agent <name> [--provider <provider>]` and
a smoke run before relying on them. The verified rows were last confirmed
with Harbor 0.31.0 and the pinned CLIs: one task and the canary per agent
and provider, run and graded under these allowlists. grok-build's setup
reaches the Ubuntu mirrors because Harbor's adapter always runs `apt-get
install ca-certificates`.

The agent-phase list is exactly this table, whatever the host exports.
Harbor adds the host of any inference endpoint it resolves for an agent,
including one named by a `*_BASE_URL` variable in the environment of
`tdb run`, unless the run lists hosts itself. `tdb run` therefore repeats
the list of the task copies as `agents[].extra_allowed_hosts` in `job.yaml`,
which adds nothing and switches that off: an agent pointed at another
endpoint fails at the egress block instead of quietly reaching it.

## Refused agents

These Harbor agents were evaluated and are refused by `tdb run` with the
reason below. Any other Harbor agent is refused as unsupported.

| Agent | Reason |
| --- | --- |
| `antigravity-sdk` | Harbor's runner enables every Antigravity SDK tool, including the Google-side `search_web` and `read_url_content`, and offers no option to disable them. |
| `antigravity-cli` | Harbor's adapter rewrites the Antigravity CLI settings on every run and offers no option to disable its web search tool. |
| `kimi-code` | Harbor records no ATIF trajectory for it, so the grader cannot verify closed book and every trial would score 0. |
| `muse-code` | No ATIF trajectory (every trial would score 0), no documented way to disable its web tools, and Harbor cannot pin its version. |

The evidence behind these reasons and what would have to change to accept
one of these agents are in [Closed book](closed-book.md#relaxing-the-policy).

## Adding or updating an agent

Everything lives in `src/trialdesignbench/agents.py`:

1. Read the agent's Harbor adapter (`harbor agent schema <name>` lists its
   kwargs). Check how it installs (does it skip when the pinned version is
   present?), which credentials it reads, which web tools it exposes and how
   to disable them, and that it writes an ATIF trajectory. Run the
   [probe](closed-book.md#probing-an-agent) to learn which of its web tools
   run on the provider's servers; those are the ones that need a switch.
   Check how the adapter passes the instruction to the CLI; add a subclass
   to `trialdesignbench.harbor_agents`, named in the profile's
   `harbor_class`, with a rewrite rule if the adapter still passes it as an
   argument (tests check both).
2. Add a pin to `ImagePins` and a matching `ARG` and label to the Dockerfile
   (a test enforces this), plus any closed-book settings the image must carry.
3. Add an `AgentProfile` to `AGENTS`: providers, pin, `preinstalled` or
   `setup_hosts`, an `Effort` (the Harbor kwarg that carries the reasoning
   effort and the levels it accepts, from `harbor agent schema <name>` and
   the CLI's help), Harbor's name for the adapter (`harbor_name`),
   closed-book `kwargs` (Harbor's `disable_web_search` first) and `env`,
   `disabled_tools`, and an optional `Subscription`. Add a new provider to
   `PROVIDERS` if needed.
4. Add the agent to the tables on this page (a test checks the supported,
   reasoning effort, and refused lists), and make sure the grader's
   `WEB_TOOL_NAMES` covers its disabled tools (also tested).
5. Run `tdb env check --canary --agent <name>` and a smoke run, then set
   `verified=True`.
