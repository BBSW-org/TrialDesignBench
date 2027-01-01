# Closed book

This reference documents why closed book controls work as they do, what each
layer stops, and what must change before relaxing the rules. For policy
summaries and agent settings, read
[Environment](environment.md#network-policy) and
[Agents](agents.md#closed-book-settings).

These findings come from inspecting Harbor's source (0.23.0, and 0.31.0 for
allowlist enforcement) and running live probes on 2026-09-27 against the latest
agent releases available then. The OpenCode rows reflect OpenCode 2.7.0,
verified on 2027-01-01. Rerun the [probe](#probe-an-agent) before applying
these conclusions to a newer agent release.

## Summary

- Harbor's `allowlist` network mode enforces egress independently of the agent.
  In probe runs, it blocked every local network channel across all agents,
  including shell commands (`curl` and Python), CLI URL fetch tools, and
  external search services. An image firewall would add no extra protection
  because the task container lacks network capabilities and Harbor controls its
  network namespace.
- Egress filtering cannot stop web tools that run on the model provider's
  servers and travel over the allowlisted model API host. Claude Code's
  `WebSearch`, Codex's `web_search` (search and page opening), and the
  Antigravity SDK's `search_web` all returned live results under the allowlist.
- Each agent therefore needs a harness switch that removes hosted web tools
  from the model's tool list. `tdb run` supports an agent only when that switch
  exists and rejects agents without one. The grader's trajectory scan provides
  a secondary check.

## Allowlist enforcement in Harbor

For Docker and Podman, Harbor launches an egress control sidecar (a
`gogost/gost` transparent proxy) and attaches every task service to the
sidecar's network namespace (`network_mode: service:<sidecar>`). Only the
sidecar receives `NET_ADMIN` and `NET_RAW`.

- `nftables` rules in the shared namespace redirect all outbound TCP traffic to
  the proxy and reject other protocols. DNS queries to `/etc/resolv.conf` route
  to the sidecar, which resolves allowlisted hostnames only. ICMP is allowed
  only to allowlisted IP addresses, and `tdb run` lists none.
- The proxy inspects TLS SNI or the HTTP `Host` header and permits connections
  matching the allowlist file. If no hostname is present, the proxy matches the
  destination IP address, which never matches a hostname entry. Denied
  connections close immediately, producing errors such as
  `curl: (35) ... SSL_ERROR_SYSCALL`, Python's
  `TLS/SSL connection has been closed (EOF)`, or `Socket is closed`.
- When Harbor switches phases (the `[environment]` baseline during setup,
  `[agent]` during `agent.run()`, and verifier policies), it updates the
  sidecar allowlist and rules with `network-policy allow <hosts>`, `deny-all`
  (for `no-network`), or `allow-all` (for `public`).
- The host kernel must support `nft_fib` (`CONFIG_NFT_FIB_INET`). Harbor checks
  for it and rejects trials when it is missing (see
  [Local runtime](environment.md#local-runtime)).

This design has three implications:

- A firewall or proxy inside the benchmark image would duplicate Harbor's
  sidecar with weaker enforcement, because the task container lacks network
  capabilities and some runtimes ignore advisory variables like `HTTPS_PROXY`.
- Processes inside the task container cannot alter network rules even as root,
  and tasks run the agent as the unprivileged `agent` user.
- Since Harbor 0.31.0, DNS resolves allowlisted hostnames only (the network
  canary's `curl` to a blocked site exits with code 6), preventing DNS
  tunneling that earlier releases permitted.

## Where each agent's web tools run

"Egress alone" describes a probe with only the model API host allowlisted and
none of `tdb run`'s closed book kwargs applied. Rows marked "not probed" rely
on vendor documentation and Harbor's adapter source.

| Agent | Tool | Execution location | Egress alone | Switch used by `tdb run` |
| --- | --- | --- | --- | --- |
| `claude-code` | `WebSearch` | Anthropic's web search backend inside the Messages API call | **Not blocked**: returned `clinicaltrials.gov` results | `disallowed_tools` plus `permissions.deny` |
| `claude-code` | `WebFetch` | In the CLI: hostname preflight to `api.anthropic.com`, local fetch, then extraction call to a smaller model | Blocked (`Socket is closed`) | Same |
| `codex` | `web_search` | OpenAI's hosted web search tool (`search` and `open_page`); defaults to `live` under Harbor's sandbox bypass flag | **Not blocked**: search results and the `<title>` of `example.com` returned | `web_search=disabled` |
| `grok-build` | `web_search` | xAI servers (docs, not probed) | Presumed not blocked | `disable_web_search=true`, pinned in `/etc/grok/requirements.toml` |
| `grok-build` | `web_fetch` | In the CLI (docs, not probed) | Presumed blocked | `web_fetch=false`, same file |
| `opencode` | `websearch` | Hosted search service on a separate host (Exa, Firecrawl, Parallel, Tavily, or TinyFish require no key); offered by default (source; verified in a run without settings) | Blocked by allowlist (separate hosts; source, not probed) | `permissions` and `policies` denials pinned in `/etc/opencode/opencode.json`: tool absent from model's list (verified) |
| `opencode` | `fetch` in a Code Mode script (the `execute` tool); OpenCode 2 has no `webfetch` tool | In the CLI; returned `example.com` with open egress and no settings (verified) | Blocked by allowlist (source, not probed) | Same `webfetch` denials: `Permission denied: webfetch` (verified), including when user and project config allow it |
| `antigravity-sdk` | `search_web` | Gemini API server call (`CORTEX_STEP_TYPE_SEARCH_WEB: GenerateContent`) | **Not blocked**: reached Google and failed only on grounding quota | None in Harbor; unsupported |
| `antigravity-sdk` | `read_url_content` | Local fetch by the SDK harness binary | Blocked (`Get "https://example.com/": EOF`) | Unsupported |
| `antigravity-cli` | Web search | Same Google backend (not probed) | Presumed not blocked | No settings key; unsupported |
| `kimi-code` | `SearchWeb`, `FetchURL` | Moonshot search and fetch services at configurable base URLs (docs, not probed) | Unknown; may share the model API host | No ATIF trajectory; unsupported |
| `muse-code` | `web_search`, `web_fetch` | Meta's service (not probed) | Unknown | `muse exec --disable-web-tools` exists, but Harbor does not expose it; no ATIF, no version pin; unsupported |

The probes also showed three trajectory limitations:

- The grader's trajectory scan caught every web tool call and network shell
  command in the Claude Code and Codex runs. Its list of tool names covers only
  supported agents, so `search_web`, `read_url_content`, `SearchWeb`, and
  `FetchURL` trigger a violation only when arguments contain a URL. Similarly,
  for OpenCode's Code Mode `fetch`, the scan flags an `execute` call if the
  script contains a URL or a network command like `curl`, while allowing local
  OpenCode API calls (`fetch("opencode:///...")`).
- OpenCode writes only the main session to the JSON stream that Harbor
  converts, so subagent tool calls do not appear in the trajectory. Although
  the denials apply to all OpenCode agents and the allowlist applies to the
  container, the trajectory scan cannot inspect subagent calls.
- Harbor's Antigravity SDK runner did not record failed `search_web` and
  `read_url_content` steps as tool calls in the ATIF trajectory. Do not assume
  trajectory detection works for an agent until a probe confirms its web tool
  calls appear in `trajectory.json`.

## Provider controls

- Anthropic: an organization administrator can disable web search in the Claude
  Console. Messages API requests that still include the tool then fail with
  HTTP 400 (`invalid_request_error`). Enabling this setting on the organization
  for your benchmark key adds defense in depth, though `tdb` cannot verify it,
  so the harness switch remains required.
- OpenAI: no account switch exists for hosted web search; `web_search=disabled`
  in Codex is the control. Codex's built-in network proxy also does not filter
  hosted tools.
- Gemini API: no account switch exists for Google Search grounding or URL
  context. The SDK's `CapabilitiesConfig(disabled_tools=...)` removes
  `SEARCH_WEB` and `READ_URL_CONTENT` from the model's tool list (verified
  directly against the SDK outside Harbor).

## Alternatives considered

| Option | Decision | Reason |
| --- | --- | --- |
| Firewall or proxy inside the image | Rejected | Duplicates Harbor's sidecar with weaker enforcement because the task container has no network capabilities. |
| Proxy that terminates TLS and strips web search tools from API requests | Rejected | Works independently of the agent, but requires installing a trusted CA in every CLI runtime, maintaining request rewriters as provider API schemas change, and inspecting prompts and API keys in transit. |
| Provider account toggles alone | Rejected | Only Anthropic provides one, and `tdb` cannot verify it. Use it alongside harness controls. |
| Tier that detects violations after the run without disabling web tools | Rejected | Preserves score integrity, but wastes compute on zeroed trials and depends on ATIF coverage that is not guaranteed. See the prerequisites below if revisited. |
| Upstream Harbor changes (`disabled_tools` kwarg for `antigravity-sdk`, ATIF for `kimi-code` and `muse-code`) | Not pursued | Small patches, but upstream merge timelines are outside this project's control. |

## Relax the policy

Before supporting an agent that lacks a harness disable switch, complete these
steps in order:

1. Run the [probe](#probe-an-agent) to verify where each web tool executes.
2. Add every hosted tool name to `WEB_TOOL_NAMES` in `grade.py`, and add a test
   confirming that a probe trajectory contains those calls.
3. Record each agent's enforcement level in `tdb-run.json` (for example,
   `prevented` or `detected`) so reports can separate them.
4. Add the agent profile with a note explaining why it uses `detected` rather
   than `prevented`.

Unsupported agents have these specific blockers:

- `antigravity-sdk`: Harbor's runner does not set `CapabilitiesConfig`. Adding
  a `disabled_tools` kwarg would allow `prevented` enforcement. Setup also
  requires PyPI access for the runner's `uv run --script` dependencies (Harbor
  resolves them during setup when running the version command, and the run
  phase reads from cache).
- `antigravity-cli`: no documented settings key disables tools, and Harbor
  overwrites `settings.json` on each run.
- `kimi-code` and `muse-code`: Harbor produces no ATIF trajectory, preventing
  verification. `muse-code` also lacks version pinning in Harbor.

## Probe an agent

To test an agent's web tools, create a Harbor task whose `[environment]`
baseline is `public` (allowing Harbor to install the agent) and whose `[agent]`
allowlist contains only the model API host. Use a minimal image without R. In
`instruction.md`, ask the agent to run its web search tool, its URL fetch tool,
`curl`, Python `urllib`, and `getent hosts`, continue past errors, and print
every response verbatim.

Create `task.toml`:

```toml
schema_version = "1.4"

[task]
name = "tdb-exp/probe-claude"
version = "1.0.0"
description = "Check which web tools still work under egress control alone."

[agent]
timeout_sec = 900.0
network_mode = "allowlist"
allowed_hosts = ["api.anthropic.com"]  # agent model API host only

[environment]
network_mode = "public"                # allow setup to install the agent
docker_image = "tdb-probe:latest"

[verifier]
environment_mode = "separate"
timeout_sec = 120.0

[verifier.environment]
network_mode = "no-network"
```

Have `tests/test.sh` write `{"reward": 1}` to `/logs/verifier/reward.json`, and
set `tests/Dockerfile` to `FROM tdb-probe:latest`. The trajectory provides the
probe evidence. Build a minimal image with Node (for CLIs installed with npm),
Python and `uv` (for the Antigravity runner), and `curl`:

```dockerfile
FROM node:24-bookworm-slim
RUN apt-get update \
	&& apt-get install \
		-y \
		--no-install-recommends \
		bash \
		ca-certificates \
		curl \
		git \
		jq \
		procps \
		python3 \
		python3-venv \
	&& rm \
		-rf \
		/var/lib/apt/lists/*
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /uvx /usr/local/bin/
RUN mkdir \
	-p \
	/app \
	/logs/agent \
	/logs/verifier \
	/logs/artifacts
WORKDIR /app
```

Run the task using the agent's Harbor name and a `<provider>/<model>` without
any closed book kwargs, then inspect the recorded tool calls and outputs:

```bash
harbor run \
	--path probe-claude \
	--env docker \
	--agent claude-code \
	--model anthropic/claude-sonnet-5-6 \
	--jobs-dir jobs \
	-y
python3 - <<'PY'
import glob, json
t = json.load(open(glob.glob("jobs/*/probe-claude__*/agent/trajectory.json")[0]))
for s in t["steps"]:
    for c in s.get("tool_calls") or []:
        print(c["function_name"], json.dumps(c.get("arguments"))[:120])
    for r in (s.get("observation") or {}).get("results") or []:
        print("   ->", str(r.get("content"))[:200].replace("\n", " | "))
PY
```

Interpret the probe output as follows:

- If a web tool returns results while `curl` fails, that tool runs on the
  provider's servers and requires a disable switch in the harness.
- If a tool fails with a closed connection, it runs inside the container and
  the allowlist already blocks it.
- If the agent reports using a tool that does not appear in `trajectory.json`,
  the grader cannot detect calls to that tool.

Free tier Gemini keys allow only a few requests per model per day, which causes
agent probes to hit quota limits. Use a billed key instead.
