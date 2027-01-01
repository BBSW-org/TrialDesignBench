# Environment

Both the agent and the verifier run on one shared, pinned Docker image.

## Contents

| Component | Pin |
| --- | --- |
| Base | `rocker/r-ver:4.6.1` (amd64 and arm64) |
| CRAN packages | Posit Package Manager snapshot `2026-09-27` |
| R packages | `gsDesign`, `gsDesign2`, `rpact`, `lrstat`, `graphicalMCP`, `eventPred`, `survival`, `mvtnorm`, `jsonlite`, `dplyr`, `ggplot2`, `digest` |
| Python | 3.12 (Ubuntu noble) with `uv` 0.14.0 |
| Node | 24.21.0 LTS |
| Agent CLIs | Claude Code 2.1.358, Codex CLI 0.180.0, OpenCode 2.7.0 (preinstalled) |
| Agent settings | System configs owned by root that user and project config cannot override: `/etc/opencode/opencode.json` for OpenCode, and `/etc/grok/requirements.toml` for Grok Build 1.0.116 (installed by Harbor at setup) |
| Skills | `RConsortium/pharma-skills` at a pinned commit, in `/skills/<name>/SKILL.md` |
| Grader | `trialdesignbench[judge]` (the grader with all judge SDKs) at the package version, in `/opt/tdb/venv` |

Version pins live in `trialdesignbench.environment.PINS`. `tdb env build`
passes them as build arguments and records them as image labels
(`org.trialdesignbench.*`). The test suite fails if Dockerfile `ARG` defaults
diverge from those pins. Because trials cannot download an updated catalog,
OpenCode uses the model catalog bundled with the pinned CLI; supporting a newer
model requires bumping the CLI pin.

The image defines a nonroot `agent` user that owns `/app` and `/logs`. Tasks
run the agent as that user (`[agent] user = "agent"`), preventing edits to
`/etc/resolv.conf` or interference with Harbor's egress sidecar.

## Build and check

```bash
uv run tdb env build # native platform, tag trialdesignbench-env:<version>
uv run tdb env build \
	--platform linux/amd64 \
	--platform linux/arm64 \
	--push \
	--tag ghcr.io/org/tdb-env:1.0.0
uv run tdb env check # tools, R packages, skills, versions
# plus the network canary (requires harbor)
uv run tdb env check \
	--canary \
	--agent grok-build
```

`--tdb-source local` (the default in a source checkout) builds a wheel from the
current checkout and installs it with dependencies locked in `uv.lock`. Pass
`--tdb-source pypi` to install the published package instead.

## Network policy

Closed book execution guards against three information channels: container
egress, hosted web tools, and parametric memory.

### Container egress

Every task uses `network_mode = "allowlist"` with two phases that Harbor
switches between inside the same container:

| Phase | `task.toml` table | Active during | Allowed hosts |
| --- | --- | --- | --- |
| Setup | `[environment]` | Environment start, healthcheck, agent setup | Model API hosts, plus install hosts for agents Harbor installs at setup |
| Agent | `[agent]` | `agent.run()` | Model API hosts only |

`tdb build` writes both allowlists empty; `tdb run` fills them from the agent
registry (`trialdesignbench.agents`, see [Agents](agents.md#network)). Claude
Code, Codex, and OpenCode are preinstalled at pinned versions, so Harbor skips
installation, both allowlists stay identical, and trials need no package
registry access. Harbor's `grok-build` adapter reinstalls its CLI during every
setup regardless of the image, so Ubuntu mirrors and `x.ai` are reachable
during setup only. The agent process starts only after Harbor switches to the
agent phase allowlist. `tdb run` rejects any `--agent-version` that differs
from the pin.

Hostnames are exact (no wildcards) to stay portable across container runtimes.
`tdb run` restricts allowlists strictly to the agent host table: it omits
`--allow-agent-host` and `--allow-environment-host`, and its
`extra_allowed_hosts` entries repeat the agent phase list so Harbor does not
add inference hosts from the environment (see [Agents](agents.md#network)).

Harbor enforces the allowlist with an egress sidecar that shares the task
container's network namespace. `nftables` redirects outbound TCP to a
transparent proxy that checks TLS SNI or the HTTP `Host` header against the
allowlist and closes nonmatching connections. DNS resolves allowlisted names
only, and all other protocols are rejected. Because only the sidecar holds
network capabilities, an image firewall would add no extra protection. Probe
runs verified that the sidecar blocks shell commands and each CLI's local URL
fetch tools; see [Closed book](closed-book.md#allowlist-enforcement-in-harbor).

The verifier container runs with its own allowlist containing only the judge
provider's API host (`api.anthropic.com` for the default judge; see
[Judge](judge.md#network)). Because the grader is preinstalled, the verifier
needs no PyPI access.

### Hosted web tools

Web tools that run on the model provider's servers travel over the allowlisted
model API host, so container egress controls cannot block them. Probe runs confirmed that
Claude Code's `WebSearch`, Codex's `web_search`, and the Antigravity SDK's
`search_web` return live results under the agent allowlist (see
[Closed book](closed-book.md#where-each-agents-web-tools-run)). Each supported
agent disables these tools in its harness, and `tdb run` rejects agents that
lack a disable switch:

- Claude Code: `--disallowedTools WebSearch,WebFetch` plus a settings file with
  `permissions.deny` for the same tools.
- Codex: `web_search=disabled`.
- Grok Build: `disable_web_search=true` and `web_fetch` turned off in Harbor's
  generated config and in `/etc/grok/requirements.toml` (owned by root so user
  config cannot override it).
- OpenCode: `websearch` and `webfetch` denied through `permissions` (removing
  them from the model's tool list) and `policies` (blocking calls regardless of
  other rules), written to both Harbor's trial config and
  `/etc/opencode/opencode.json` (owned by root so user, project, and Console
  workspace config cannot override it).
- Antigravity (`antigravity-sdk`, `antigravity-cli`): unsupported. Harbor's SDK
  runner enables all tools without setting `disabled_tools`, and its CLI
  adapter overwrites the settings file on each run. Neither exposes a switch to
  disable web tools. Because `search_web` runs inside the Gemini API call, the
  allowlist does not block it (`read_url_content` is a local fetch and is
  blocked). `tdb run` rejects both adapters.
- MCP servers: `tdb run` adds no MCP servers.

The allowlist already blocks local fetch tools (Claude Code `WebFetch`,
OpenCode's Code Mode `fetch`, and Grok Build `web_fetch`); disabling them in
the harness avoids wasted tool calls. After the run, the grader scans the ATIF
trajectory for web tool calls, URLs in tool arguments, and network shell
commands (see [Grade](grade.md)).

### Parametric memory

Container and harness controls cannot block a model's training data. To manage
parametric memory, the task prompt instructs the agent to use only the provided
document, the judge fails any criterion supported by an external source, and
`task.json` records whether the document is publicly indexed so reports can
split results by exposure. Contamination probes (such as asking the agent to
identify the trial from the document alone) can build on that metadata.

## Network canary

The network canary is a Harbor task that uses the same two phase policy. Its
environment healthcheck runs inside the agent container under the setup policy
and verifies that `https://clinicaltrials.gov` and
`https://pubmed.ncbi.nlm.nih.gov` fail while each model API host connects. The
verifier scores 1 only when all checks pass.

- Run `tdb env check --canary --agent <name> [--provider <provider>]` to execute
  the canary with Harbor's `oracle` agent. Its solution repeats the probe during
  `agent.run()` and also checks that the agent's install hosts are blocked
  there.
- Pass `--canary` to `tdb run` to run the canary as the first task of a job
  (setup phase). `tdb report` exits with an error if a job's canary did not
  pass.

## Local runtime

Use Linux when possible. Harbor's `allowlist` mode requires a Linux kernel with
`nft_fib` support. Docker Desktop's LinuxKit kernel can lack `nft_fib`, causing
Harbor to reject the network policy. On macOS, use OrbStack or a remote Linux
Docker host. `tdb env check` prints a warning if it detects Docker Desktop.
