# Judge

The rubric judge is the LLM that grades each answer against hidden rubric
criteria. It runs inside the separate verifier container (or wherever you run
`tdb grade`), using configuration and credentials independent of the evaluated
agent. For details on judge inputs and scoring, see
[Grade](grade.md#rubric-judging). To measure a judge against reviewer verdicts
before relying on its scores, see [Calibration](calibration.md).

## Judges

Each model provider has one judge named after the provider identifier (the same
`<provider>/` prefix used by `tdb run --model`). For a provider `p`:

- The judge model uses `p/<model>` (for example, `anthropic/claude-opus-5-6`)
  in `--judge-model` or `TDB_JUDGE_MODEL`.
- The backend name is `p` (`tdb grade --judge`, and `judge.name` in
  `grade.json`).
- The class name capitalizes each segment of `p` separated by hyphens, removes
  the hyphens, and appends `Judge`.
- The optional SDK extra is `judge-p`, and `judge` installs all extras.
- The API key variable and egress host match the provider entry.

This table lists the judges registered in `trialdesignbench.judge.API_JUDGES`:

| Judge | Class | Default model | API | SDK (extra) | Key | Host |
| --- | --- | --- | --- | --- | --- | --- |
| `anthropic` | `AnthropicJudge` | `anthropic/claude-opus-5-6` | Messages API | `anthropic` (`judge-anthropic`) | `ANTHROPIC_API_KEY` | `api.anthropic.com` |
| `openai` | `OpenaiJudge` | `openai/gpt-6.3-astra` | Responses API | `openai` (`judge-openai`) | `OPENAI_API_KEY` | `api.openai.com` |
| `xai` | `XaiJudge` | `xai/grok-4.7` | gRPC chat API | `xai-sdk` (`judge-xai`) | `XAI_API_KEY` | `api.x.ai` |
| `opencode-go` | `OpencodeGoJudge` | `opencode-go/grok-4.7` | OpenAI compatible gateway | none (standard library) | `OPENCODE_API_KEY` | `opencode.ai` |

Every provider available to [supported agents](agents.md) has a matching judge,
so you can grade a run with either the agent's provider or a different one. All
judges share the same prompt, structured JSON response schema (one result per
criterion), majority voting, retry backoff, and log format; only the API
transport differs. If a question's judge call still fails after retries, every
criterion for that question records `error` and the trial reward becomes 0.

## Configuration

| Setting | Default | Inside Harbor (`tdb run`, `tdb regrade`) | Standalone (`tdb grade`) |
| --- | --- | --- | --- |
| Judge | Provider of the judge model (`anthropic`) | Provider of the built judge model | `--judge anthropic\|openai\|xai\|opencode-go\|fake` (default: provider of the model) |
| Model | `anthropic/claude-opus-5-6` | Fixed per task at build time: `tdb build --judge-model <provider>/<model>` writes `TDB_JUDGE_MODEL` to `[verifier.env]` | `--judge-model <provider>/<model>`, else `TDB_JUDGE_MODEL`, else the judge's default |
| Votes | 1 | 1 | `--judge-votes K` (majority of K calls; ties become `unclear`) |

Always write judge models as `<provider>/<model>`. `tdb build` and `tdb grade`
reject unprefixed model IDs and providers without a judge, preventing rubrics
from going to an unintended API. `tdb build` writes the selected provider's key
variable and API host into each task automatically (see
[Authentication](#authentication) and [Network](#network)).

`tdb-build.json`, `tdb-run.json`, and every `grade.json` record the judge
model, prompt SHA-256 hash, and SDK version. To regrade Harbor trials with a
different judge model without rerunning agents, rebuild the tasks with
`--judge-model` and run `tdb regrade`.

### `anthropic`

`AnthropicJudge` calls the Anthropic Messages API with structured JSON output
(`output_config.format`) through the official `anthropic` SDK. For forward
compatibility, it omits `temperature` for the `claude-fable`, `claude-mythos`,
`claude-opus`, `claude-sonnet`, and `claude-haiku` families (including older
models such as Haiku 4.5) so they use API default sampling. Other models
receive `temperature=0`. Requests omit `top_p` and `top_k`.

### `openai`

`OpenaiJudge` calls the OpenAI Responses API with strict JSON schema output
(`text.format`) through the official `openai` SDK. Requests set `store=false`
so OpenAI does not retain the exchange, and omit sampling parameters because
reasoning models reject them (other models use API defaults).
`max_output_tokens` (16000) covers both reasoning and answer tokens; responses
stopping as `incomplete` are retried.

### `xai`

`XaiJudge` uses the official `xai-sdk`, which communicates over gRPC to
`api.x.ai` on port 443 (the same host used by xAI's REST API, keeping the
verifier allowlist identical). Requests pass the result schema as a JSON schema
response format and omit sampling parameters. Transport retries in the SDK are
disabled so every attempt appears in the judge log, and replies truncated at
`max_tokens` are retried. The log records the gRPC finish reason and token
usage, including reasoning tokens.

### `opencode-go`

`OpencodeGoJudge` calls the
[OpenCode Go](https://opencode.ai/v2/docs/console/go/) gateway (an OpenAI
compatible API) with structured JSON output using Python's standard library, so
you need no extra package. Pass `opencode-go/<id>` using IDs from the gateway's
[model list](https://opencode.ai/inference/go/v1/models). Although the catalog
lists each model's native API (Chat Completions for most models, Responses API
for the GPT, Grok, and Muse families), the gateway serves text models over both
APIs. The judge defaults to Chat Completions and falls back once to the other
protocol if the gateway returns `ModelProtocolUnsupported`. Each question log
records the protocol used. Requests omit sampling parameters and send both a
stable `x-opencode-session` header (required by the gateway) and a
`trialdesignbench/<version>` user agent (since the gateway blocks generic HTTP
library user agents).

!!! warning "OpenCode Go models that train on request data"

    Some OpenCode Go models, such as `beam-contributor`, train on request data.
    The gateway rejects them with HTTP 400 (`This Go model trains on request
    data`) unless workspace privacy settings allow training endpoints. Because
    the judge sends hidden rubrics, keep that setting off and use models that
    do not train on request data, such as `opencode-go/grok-4.7` or
    `opencode-go/kimi-k3.1-pro`. A rejected model marks all criteria for that
    question `error` and sets the trial reward to 0.

## Authentication

Export the API key for your judge's provider:

| Judge | Key | Console |
| --- | --- | --- |
| `anthropic` | `ANTHROPIC_API_KEY` | [Claude Console](https://platform.claude.com/) |
| `openai` | `OPENAI_API_KEY` | [OpenAI Platform](https://platform.openai.com/) |
| `xai` | `XAI_API_KEY` | [xAI Console](https://console.x.ai/) |
| `opencode-go` | `OPENCODE_API_KEY` | [OpenCode Console](https://opencode.ai/console) (Go subscription) |

The judge cannot use agent subscription credentials
(`CLAUDE_CODE_OAUTH_TOKEN` or Codex's `auth.json`).

- `tdb run` and `tdb regrade`: export the API key for the built judge model's
  provider (for example, `OPENAI_API_KEY` for tasks built with
  `--judge-model openai/<model>`). Each task's `[verifier.env]` references the
  key as `"${...}"`, so Harbor copies it into the verifier container only.
  Harbor prompts before forwarding host environment variables; pass `--yes` to
  `tdb run` to skip the prompt. `tdb run` exits with an error before launch if
  the judge key is missing, regardless of agent or `--auth` mode.
- `tdb grade`: export the provider's key and install the judge's SDK extra
  (`uv add "trialdesignbench[judge-openai]"` for one judge, or
  `uv add "trialdesignbench[judge]"` for all judges). The shared Docker image
  includes all SDK extras, and `opencode-go` needs none.

```bash
export ANTHROPIC_API_KEY=...
uv run tdb grade \
	path/to/submission \
	--rubrics "tmp/dataset/<task_id>/rubrics.json" \
	--out "graded/<task_id>" \
	--trajectory path/to/trajectory.json \
	--judge-model anthropic/claude-opus-5-6 \
	--judge-votes 3
```

When the agent and judge share a provider under `--auth api` (for example,
`claude-code` with the default judge), one exported key serves both. Under
`claude-code --auth subscription`, keep `ANTHROPIC_API_KEY` exported for the
judge; Harbor withholds it from the agent (see
[Agents](agents.md#subscriptions)).

## Network

The verifier container's allowlist includes only the judge provider's API host
(the Host column in the judges table, plus PyPI hosts when built with
`tdb build --grader-source pypi`). Only the judge key and `TDB_JUDGE_MODEL`
enter the verifier, so host variables like `ANTHROPIC_BASE_URL` or
`OPENAI_BASE_URL` do not affect Harbor runs. Standalone `tdb grade` respects
each SDK's defaults for those variables; `XaiJudge` always connects to
`api.x.ai:443`, and `OpencodeGoJudge` always calls
`https://opencode.ai/inference/go/openai/v1`.

## Dry runs without a key

For tests and pipeline checks without API credentials, run
`tdb grade ... --judge fake --fake-verdict pass` to use `FakeJudge`.

## Add a judge

All judge code lives in `src/trialdesignbench/judge.py` and follows the
provider naming convention:

1. If the provider is missing from `trialdesignbench.providers.PROVIDERS`, add
   its name, title, API key variable, and exact API host.
2. Add an `ApiJudge` subclass named `<Provider>Judge` with
   `backend = JudgeBackend(PROVIDERS[name], default_model, sdk=...)`. Implement
   `_request` (returns the payload logged to disk) and `_call_once` (runs one
   API call and raises a retryable error on transient failures). Import the
   official SDK lazily and register the class in `API_JUDGES`.
3. Add the `judge-<provider>` extra to `pyproject.toml`, include it in `judge`,
   and add the SDK to the `dev` dependency group so stub client tests run in
   CI.
4. Add the new judge to the tables on this page and add a changelog entry
   (tests check the class name, extras, and documentation tables).
5. Run the live test (`TDB_LIVE_JUDGE_TESTS=1 uv run pytest
   tests/test_judge.py -k live`) and grade a submission end to end with
   `tdb grade --judge-model <provider>/<model>`.
