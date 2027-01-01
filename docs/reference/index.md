# API reference

Core modules can be imported without CLI dependencies and do not import Harbor.
The one exception is `harbor_agents`, a plugin that Harbor imports inside its
own process and that no `tdb` command imports.

| Module | Purpose |
| --- | --- |
| [`schema`](schema.md) | Versioned Pydantic models for benchmark artifacts |
| [`dataset`](dataset.md) | Intake import, canonical dataset layout, and validation |
| [`build`](build.md) | Canonical dataset to Harbor task directories |
| [`environment`](environment.md) | Shared image pins, Dockerfile context, and build and check commands |
| [`providers`](providers.md) | Model providers shared by agents and judges (name, API key variable, and API host) |
| [`judge`](judge.md) | Judge protocol and provider judges (`AnthropicJudge`, `OpenaiJudge`, `XaiJudge`, `OpencodeGoJudge`, and `FakeJudge`) |
| [`grade`](grade.md) | Deterministic checks, rubric judging, and grade outputs |
| [`scoring`](scoring.md) | Versioned scoring rules |
| [`calibration`](calibration.md) | Judge calibration against reviewer verdicts on fixed answers |
| [`agents`](agents.md) | Supported agents, providers, credentials, hosts, and closed book settings |
| [`harbor_agents`](harbor_agents.md) | Harbor plugin agent classes that keep instructions off exec arguments and environment variables |
| [`run`](run.md) | `job.yaml` generation, allowlists, plugin copy, and run provenance manifest |
| [`canary`](canary.md) | Network canary task |
| [`report`](report.md) | Result aggregation and leaderboards |
| [`provenance`](provenance.md) | Digests, versions, and git and image identifiers |

::: trialdesignbench
