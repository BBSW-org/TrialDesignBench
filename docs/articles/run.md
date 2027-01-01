# Run

`tdb run` generates a Harbor `job.yaml`, validates credentials, and invokes
`harbor run -c job.yaml`.

```bash
uv add "trialdesignbench[harbor]"
export ANTHROPIC_API_KEY=... # agent (anthropic/ models) and judge
uv run tdb run \
	--tasks tmp/tasks \
	--agent claude-code \
	--model anthropic/claude-opus-5-6 \
	--effort high \
	--n-attempts 3 \
	--n-concurrent 2 \
	--canary
```

For supported agents, credentials, reasoning effort levels, and closed book
settings, read [Agents](agents.md). The verifier's rubric judge requires the
API key for the built judge model's provider (`ANTHROPIC_API_KEY` for the
default `anthropic/` model, `OPENAI_API_KEY` for `openai/`, `XAI_API_KEY` for
`xai/`, and `OPENCODE_API_KEY` for `opencode-go/`; see [Judge](judge.md)).

## Options

| Option | Description |
| --- | --- |
| `--agent`, `--model` | Harbor agent and `<provider>/<model>`. Repeat the pair to run a matrix in one job. |
| `--effort` | Reasoning effort level (`none`, `minimal`, `low`, `medium`, `high`, `xhigh`, `max`, or `default`), passed once for all agents or once per `--agent`. Each agent accepts a subset, and each model accepts a subset of that (see [Agents](agents.md#reasoning-effort)). If omitted, the harness default applies and `tdb run` prints a warning. |
| `--agent-version` | Agent CLI version. Must equal the pinned version (the default). |
| `--n-attempts` | Attempts per task (default: 1). |
| `--n-concurrent` | Concurrent trials (default: 2 for `api`, 1 for `subscription`). |
| `--auth api\|subscription` | Credential mode (see [Agents](agents.md#authentication)). |
| `--skill` | Extra skills (local path or git ref) passed to Harbor. The image already includes `/skills`. |
| `--task-ids` | Subset of task IDs to run. |
| `--job-name`, `--jobs-dir` | Output job location (default: `jobs/<timestamp>`). |
| `--canary` | Run the network canary as the first task. |
| `--yes` | Pass `--yes` to Harbor to skip its prompt before forwarding the judge API key to the verifier. |
| `--dry-run` | Write `job.yaml` and `tdb-run.json`, print the Harbor command, and exit. |

`tdb run` exits with an error before launching if an agent is unsupported, the
model provider does not match the agent, an effort level is invalid for the
agent, a required credential is missing, or the local Docker image has
mismatched agent pins or grader version.

## Files

```text
<jobs_dir>/<job_name>/          Harbor job directory
  job.yaml                      Generated config
  tdb-run.json                  RunManifest (provenance)
  <trial dirs...>               Written by Harbor
<jobs_dir>/<job_name>.tasks/    Task copies with both allowlists filled in
  harbor-plugin/
    tdb_harbor_agents.py        Agent classes imported by Harbor
```

Task copies live beside the job directory because Harbor deletes any job
subdirectory without a `result.json` when resuming a job.

`job.yaml` uses Harbor's `JobConfig` field names serialized as JSON (valid
YAML), so `tdb run` requires no YAML library. `job.yaml` and `tdb-run.json` record only environment variable names; secret
values are never written to disk.

## Instruction delivery

An adapter that passes `instruction.md` to a CLI as an argument or environment
variable sends it through a single `docker compose exec` call. Because Linux
limits one argument or environment string to 128 KiB (`MAX_ARG_STRLEN`) on both
the host and the container, a protocol or SAP of a few hundred kilobytes aborts
the trial before the agent starts
(`OSError: [Errno 7] Argument list too long: 'docker'`).

Harbor 0.31.0 uploads the instruction to a file and redirects stdin from it for
Claude Code, Codex CLI, and OpenCode, while its Grok Build adapter still passes
a quoted argument. `tdb run` launches every agent through Harbor's
`import_path` instead of `name`. The plugin classes in
`trialdesignbench.harbor_agents` subclass Harbor's adapters and inspect every
command for the instruction, delivering it verbatim through a file:

| Agent | Harbor transport | With the plugin |
| --- | --- | --- |
| `claude-code` | `claude --print </tmp/claude-code-instruction-<id>.txt` | Unchanged |
| `codex` | `codex exec -- - </tmp/codex-instruction-<id>.txt` | Unchanged |
| `grok-build` | `grok --single '<instruction>'` | `grok --prompt-file /installed-agent/tdb-instruction.md`, uploaded with `docker compose cp` |
| `opencode` | `opencode2 run </tmp/opencode-v2-instruction-<id>.txt` | Unchanged |

Each plugin class inherits credentials, settings, skills, sessions, cleanup,
and trajectories from Harbor's adapter. `name()` still returns `claude-code`,
`codex`, `grok-build`, or `opencode-v2` (Harbor's OpenCode 2 adapter name),
which `result.json` records and `tdb report` maps back to `opencode`.
`job.yaml` sets `import_path = "tdb_harbor_agents:<Class>"` and omits `name`
because Harbor resolves a valid `name` first and skips the plugin. Each trial's
`result.json` records the same `config.agent.import_path`.

`tdb run` copies the plugin module beside the task copies
(`<job>.tasks/harbor-plugin/tdb_harbor_agents.py`), puts that directory first
on `PYTHONPATH` when invoking `harbor`, prints the full command so you can
replay it manually, and records the plugin digest in `tdb-run.json`
(`harbor_plugin`) alongside each agent's `import_path`. Copying the file lets
the job run even when Harbor uses a separate Python environment from `tdb`. If
a future Harbor adapter passes the instruction in a format the plugin lacks a
rule for, the trial fails with `InstructionTransportError` instead of hitting
the argument size limit. Commands that do not carry the instruction pass
through unchanged.

!!! note "Grok Build excerpts long prompts"

    Grok Build receives the full instruction, but for prompts over about 100 KB
    it sends the model an excerpt with a note that the full text is saved in
    the session directory and can be read with its `read_file` tool. That
    truncation comes from the Grok Build CLI itself rather than the plugin
    transport, and the trajectory records the excerpted message. Grok Build
    models must call `read_file` to inspect the rest of a long protocol.

## Network allowlists

`tdb build` leaves both allowlists empty in every `task.toml`, and `tdb run`
fills them in the task copies:

- `[agent] allowed_hosts`, applied during `agent.run()`: the model API hosts
  for the configured agents and authentication mode.
- `[environment] allowed_hosts`, applied during agent setup: the same hosts
  plus setup install hosts for agents installed by Harbor (`grok-build`). For
  preinstalled agents, both lists are identical.

`job.yaml` repeats the agent phase list in `agents[].extra_allowed_hosts`. This
adds no extra hosts and stops Harbor from automatically allowing inference
endpoints discovered from host environment variables such as `*_BASE_URL` (see
[Agents](agents.md#network)).

For host tables, policy rules, and enforcement mechanics, read
[Agents](agents.md#network), [Environment](environment.md#network-policy), and
[Closed book](closed-book.md).

## Matrices

Repeat `--agent` and `--model` to evaluate multiple agents in one job. Because
Harbor applies one task definition to all agents in a job, every trial receives
the union of their required hosts (for example, `api.anthropic.com`,
`api.openai.com`, and any setup hosts). `tdb run` prints a warning when it
merges hosts. To enforce strict allowlists for each agent, run one job per
agent.

You can also repeat the same agent and model with different `--effort` levels.
Harbor gives each trial a unique suffix, records the agent kwargs in
`result.json`, and `tdb report` groups each effort level separately.

## Regrade

```bash
uv run tdb regrade \
	"jobs/<job>" \
	--tasks tmp/tasks-v2 \
	--job-name "<job>-regrade"
```

`tdb regrade` wraps `harbor job regrade` to rescore recorded agent outputs and
trajectories using the verifier from `--tasks` (for example, after updating a
rubric or grader). Agents do not rerun and need no agent credentials, though
the judge still requires its provider's API key (`ANTHROPIC_API_KEY` by
default).

Because Harbor requires a task directory for every trial in a job and built
task sets omit the canary, `tdb regrade` restores the canary task from the
sibling task copies directory (`<jobs_dir>/<job_name>.tasks/`) when regrading a
job run with `--canary`. Keep the job directory and its `.tasks/` sibling
together when moving a job.
