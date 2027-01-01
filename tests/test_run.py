from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import tomllib
import warnings
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.conftest import FIXTURE_TASK_ID, requires_docker
from trialdesignbench import agents, environment
from trialdesignbench.build import BuildOptions, build_tasks
from trialdesignbench.canary import CANARY_TASK_ID
from trialdesignbench.cli.main import app
from trialdesignbench.judge import JUDGE_BACKENDS, JudgeBackend
from trialdesignbench.provenance import sha256_file
from trialdesignbench.run import (
    PLUGIN_DIR,
    AgentRequest,
    RunError,
    fill_allowed_hosts,
    harbor_env,
    parse_agent_pairs,
    plan_run,
    regrade_command,
)
from trialdesignbench.schema import RunManifest

API_ENV = {
    "ANTHROPIC_API_KEY": "sk-test",
    "OPENAI_API_KEY": "sk-test",
    "XAI_API_KEY": "sk-test",
    "OPENCODE_API_KEY": "sk-test",
}


@pytest.fixture
def tasks_dir(dataset_dir: Path, tmp_path: Path) -> Path:
    out = tmp_path / "tasks"
    build_tasks(dataset_dir, out, options=BuildOptions(image="tdb-env:test"))
    return out


def plan(tasks_dir: Path, tmp_path: Path, requests: list[AgentRequest], **kw: object):  # type: ignore[no-untyped-def]
    kw.setdefault("env", API_ENV)
    return plan_run(
        tasks_dir,
        requests,
        jobs_dir=tmp_path / "jobs",
        job_name="j1",
        dry_run=True,
        **kw,  # type: ignore[arg-type]
    )


def load_job(p) -> dict:  # type: ignore[no-untyped-def]
    text = p.job_yaml.read_text()
    return json.loads(
        "\n".join(line for line in text.splitlines() if not line.startswith("#"))
    )


@pytest.fixture
def host_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """The API keys in the process environment, where Harbor reads them."""
    for name, value in API_ENV.items():
        monkeypatch.setenv(name, value)


def task_policy(p) -> tuple[list[str], list[str]]:  # type: ignore[no-untyped-def]
    """(agent-phase hosts, setup baseline hosts) of the first benchmark task."""
    task = next(
        Path(t["path"])
        for t in load_job(p)["tasks"]
        if Path(t["path"]).name != "network-canary"
    )
    config = tomllib.loads((task / "task.toml").read_text())
    assert config["agent"]["network_mode"] == "allowlist"
    return config["agent"]["allowed_hosts"], config["environment"]["allowed_hosts"]


@pytest.mark.parametrize(
    "model",
    [
        "anthropic/claude-opus-5-6",
        "anthropic/claude-sonnet-5-6",
        "anthropic/claude-haiku-5-5",
    ],
)
def test_dry_run_job_yaml(tasks_dir: Path, tmp_path: Path, model: str) -> None:
    p = plan(
        tasks_dir,
        tmp_path,
        [AgentRequest("claude-code", model)],
        n_attempts=3,
        n_concurrent=2,
    )
    job = load_job(p)
    assert p.job_yaml == (tmp_path / "jobs" / "j1" / "job.yaml").resolve()
    assert job["job_name"] == "j1"
    assert job["schema_version"] == 2 and job["n_samples"] == 3
    assert job["n_concurrent_trials"] == 2
    assert job["environment"] == {"type": "docker"}
    (agent,) = job["agents"]
    # The plugin class, never Harbor's agent name (a valid name wins over
    # import_path in Harbor's factory and would bypass the plugin).
    assert agent["import_path"] == "tdb_harbor_agents:ClaudeCode"
    assert "name" not in agent
    assert agent["model_name"] == model
    kwargs = agent["kwargs"]
    assert kwargs["version"] == environment.PINS.claude_code_version
    assert kwargs["disable_web_search"] is True
    assert kwargs["config"] == {"permissions": {"deny": ["WebSearch", "WebFetch"]}}
    assert agent["env"]["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert agent["env"]["DISABLE_TELEMETRY"] == "1"
    assert "mcp_servers" not in agent
    # Harbor keeps its hands off an allowlist the run lists itself: the agent
    # entry repeats the list of the task copies and adds nothing to it.
    assert agent["extra_allowed_hosts"] == task_policy(p)[0] == ["api.anthropic.com"]
    assert "extra_allowed_hosts" not in job["environment"]
    assert "model_api_key_name" not in agent and "base_url" not in agent
    assert (
        "--allow-agent-host" not in p.command
        and "--allow-environment-host" not in p.command
    )
    assert p.command == ["harbor", "run", "-c", str(p.job_yaml)]

    # The plugin is copied beside the task copies, recorded with its digest,
    # and its directory leads PYTHONPATH for the harbor process.
    plugin = p.manifest.harbor_plugin
    assert plugin is not None and plugin.module == "tdb_harbor_agents"
    plugin_path = Path(plugin.path)
    assert plugin_path == (tmp_path / "jobs" / "j1.tasks" / PLUGIN_DIR).resolve() / (
        "tdb_harbor_agents.py"
    )
    assert plugin.sha256 == sha256_file(plugin_path)
    assert plugin_path.read_bytes() == (
        Path(agents.__file__).with_name("harbor_agents.py").read_bytes()
    )
    assert p.env == {"PYTHONPATH": str(plugin_path.parent)}
    assert p.manifest.agents[0].import_path == "tdb_harbor_agents:ClaudeCode"

    # Task copies live beside the job dir with the allowlist filled in.
    (task,) = job["tasks"]
    assert Path(task["path"]).parent == (tmp_path / "jobs" / "j1.tasks").resolve()
    # Claude Code is preinstalled, so setup needs no extra hosts.
    assert task_policy(p) == (["api.anthropic.com"], ["api.anthropic.com"])
    # Source tasks are untouched.
    src = tomllib.loads((tasks_dir / FIXTURE_TASK_ID / "task.toml").read_text())
    assert src["environment"]["allowed_hosts"] == []
    assert src["agent"]["allowed_hosts"] == []

    manifest = RunManifest.model_validate_json((p.job_dir / "tdb-run.json").read_text())
    assert manifest.auth_mode == "api"
    assert manifest.agents[0].model == model
    assert manifest.network_policy.agent_allowed_hosts == ("api.anthropic.com",)
    assert manifest.network_policy.environment_allowed_hosts == ("api.anthropic.com",)
    assert manifest.agents[0].setup_hosts == ()
    assert manifest.network_policy.disabled_tools == {
        "claude-code": ("WebSearch", "WebFetch")
    }
    assert manifest.agents[0].env_keys  # names only
    assert "sk-test" not in (p.job_dir / "tdb-run.json").read_text()
    assert "sk-test" not in p.job_yaml.read_text()


def test_codex_web_search_disabled(tasks_dir: Path, tmp_path: Path) -> None:
    p = plan(tasks_dir, tmp_path, [AgentRequest("codex", "openai/gpt-6.3-astra")])
    agent = load_job(p)["agents"][0]
    assert agent["kwargs"] == {
        "version": environment.PINS.codex_version,
        "disable_web_search": True,
    }


def test_grok_build_two_phase_policy(tasks_dir: Path, tmp_path: Path) -> None:
    p = plan(tasks_dir, tmp_path, [AgentRequest("grok-build", "xai/grok-4.7")])
    agent = load_job(p)["agents"][0]
    assert agent["kwargs"] == {
        "version": environment.PINS.grok_build_version,
        "disable_web_search": True,
        "grok_config": {"features": {"web_fetch": False}},
    }
    assert agent["env"] == {}
    # Harbor installs grok during setup: apt mirrors and x.ai are reachable
    # then, only the model API during agent.run().
    agent_hosts, setup = task_policy(p)
    assert agent_hosts == ["api.x.ai"]
    assert setup == sorted(["api.x.ai", *agents.get_profile("grok-build").setup_hosts])
    assert "x.ai" in setup and "archive.ubuntu.com" in setup
    network = p.manifest.network_policy
    assert network.agent_allowed_hosts == ("api.x.ai",)
    assert set(network.environment_allowed_hosts) == set(setup)
    assert network.disabled_tools == {"grok-build": ("web_search", "web_fetch")}
    assert p.manifest.agents[0].setup_hosts
    assert not any("unverified" in w for w in p.warnings)
    assert "sk-test" not in p.job_yaml.read_text()


@pytest.mark.parametrize(
    ("model", "host", "key"),
    [
        ("anthropic/claude-opus-5-6", "api.anthropic.com", "ANTHROPIC_API_KEY"),
        ("anthropic/claude-sonnet-5-6", "api.anthropic.com", "ANTHROPIC_API_KEY"),
        ("anthropic/claude-haiku-5-5", "api.anthropic.com", "ANTHROPIC_API_KEY"),
        ("openai/gpt-6.3-astra", "api.openai.com", "OPENAI_API_KEY"),
        ("xai/grok-4.7", "api.x.ai", "XAI_API_KEY"),
        (
            "opencode-go/grok-4.7",
            "opencode.ai",
            "OPENCODE_API_KEY",
        ),
    ],
)
def test_opencode_providers(
    tasks_dir: Path, tmp_path: Path, model: str, host: str, key: str
) -> None:
    p = plan(tasks_dir, tmp_path, [AgentRequest("opencode", model)])
    agent = load_job(p)["agents"][0]
    assert agent["model_name"] == p.manifest.agents[0].model == model
    assert agent["kwargs"] == {
        "version": environment.PINS.opencode_version,
        "disable_web_search": True,
        "opencode_config": {
            "permissions": [
                {"action": "websearch", "resource": "*", "effect": "deny"},
                {"action": "webfetch", "resource": "*", "effect": "deny"},
            ]
        },
    }
    assert agent["env"] == {
        "OPENCODE_DISABLE_MODELS_FETCH": "1",
        "OPENCODE_DISABLE_CLAUDE_CODE": "1",
    }
    # Harbor passes the key of a provider it maps itself. For the others tdb
    # names the variable, so Harbor does not fall back to another provider's.
    provider = agents.PROVIDERS[model.partition("/")[0]]
    assert agent.get("model_api_key_name") == (
        None if provider.harbor_credential else key
    )
    assert "sk-test" not in p.job_yaml.read_text()
    # The CLI is in the image: setup reaches nothing the agent phase cannot.
    assert task_policy(p) == ([host], [host])
    assert agent["extra_allowed_hosts"] == [host]
    assert not p.manifest.agents[0].setup_hosts
    with pytest.raises(RunError, match=key):
        plan(
            tasks_dir,
            tmp_path,
            [AgentRequest("opencode", model)],
            env={k: v for k, v in API_ENV.items() if k != key},
        )


@pytest.mark.parametrize("profile", agents.AGENTS, ids=lambda a: a.name)
def test_effort_sets_the_agent_kwarg(
    tasks_dir: Path, tmp_path: Path, profile: agents.AgentProfile
) -> None:
    model = f"{profile.providers[0]}/x"
    level = profile.effort.levels[-1]
    p = plan(tasks_dir, tmp_path, [AgentRequest(profile.name, model, effort=level)])
    agent = load_job(p)["agents"][0]
    assert agent["kwargs"][profile.effort.kwarg] == level
    for key, value in profile.kwargs.items():  # closed-book kwargs intact
        assert agent["kwargs"][key] == value
    spec = p.manifest.agents[0]
    assert spec.effort == level and spec.kwargs[profile.effort.kwarg] == level
    assert not any("reasoning effort" in w for w in p.warnings)

    # `default` (or no --effort) adds no kwarg, records None, and warns that
    # the harness default is not pinned.
    p = plan(
        tasks_dir,
        tmp_path,
        [AgentRequest(profile.name, model, effort=agents.DEFAULT_EFFORT)],
    )
    assert profile.effort.kwarg not in load_job(p)["agents"][0]["kwargs"]
    assert p.manifest.agents[0].effort is None
    assert any("reasoning effort" in w and "--effort" in w for w in p.warnings)

    # Claude Code and OpenCode silently ignore unknown levels: refuse first.
    with pytest.raises(RunError, match="does not accept --effort 'bogus'"):
        plan(tasks_dir, tmp_path, [AgentRequest(profile.name, model, effort="bogus")])


def test_effort_pairing() -> None:
    agents_ = ["claude-code", "codex"]
    models = ["anthropic/a", "openai/b"]
    assert [r.effort for r in parse_agent_pairs(agents_, models)] == [None, None]
    # Once for every agent, or once per agent (`default` as the placeholder).
    reqs = parse_agent_pairs(agents_, models, efforts=["high"])
    assert [r.effort for r in reqs] == ["high", "high"]
    reqs = parse_agent_pairs(agents_, models, efforts=["max", "default"])
    assert [r.effort for r in reqs] == ["max", "default"]
    with pytest.raises(RunError, match="--effort must be given once"):
        parse_agent_pairs(["a", "b", "c"], ["x/a", "x/b", "x/c"], efforts=["hi", "lo"])


def test_effort_matrix_on_one_agent(tasks_dir: Path, tmp_path: Path) -> None:
    """The same agent and model at several levels is a valid matrix."""
    requests = parse_agent_pairs(
        ["codex", "codex", "codex"],
        ["openai/gpt-6.3-astra"] * 3,
        efforts=["medium", "xhigh", "default"],
    )
    p = plan(tasks_dir, tmp_path, requests)
    job = load_job(p)
    assert [a["kwargs"].get("reasoning_effort") for a in job["agents"]] == [
        "medium",
        "xhigh",
        None,
    ]
    assert [s.effort for s in p.manifest.agents] == ["medium", "xhigh", None]
    assert not any("union" in w for w in p.warnings)  # same hosts throughout


def test_matrix_uses_host_union_with_warning(tasks_dir: Path, tmp_path: Path) -> None:
    requests = parse_agent_pairs(["claude-code", "codex"], ["anthropic/a", "openai/b"])
    p = plan(tasks_dir, tmp_path, requests)
    assert [a["import_path"] for a in load_job(p)["agents"]] == [
        "tdb_harbor_agents:ClaudeCode",
        "tdb_harbor_agents:Codex",
    ]
    assert any("union" in w for w in p.warnings)
    hosts = ["api.anthropic.com", "api.openai.com"]
    assert task_policy(p) == (hosts, hosts)

    requests = parse_agent_pairs(
        ["claude-code", "grok-build"], ["anthropic/a", "xai/b"]
    )
    p = plan(tasks_dir, tmp_path, requests)
    agent_hosts, setup = task_policy(p)
    assert agent_hosts == ["api.anthropic.com", "api.x.ai"]
    assert set(agent_hosts) < set(setup) and "x.ai" in setup


@pytest.mark.parametrize(
    ("agent", "env", "match"),
    [
        ("claude-code", {"ANTHROPIC_API_KEY": "k"}, None),
        ("codex", {"ANTHROPIC_API_KEY": "k"}, "OPENAI_API_KEY"),
        ("claude-code", {}, "ANTHROPIC_API_KEY"),
        ("grok-build", {"ANTHROPIC_API_KEY": "k"}, "XAI_API_KEY"),
    ],
)
def test_api_auth_validation(
    tasks_dir: Path, tmp_path: Path, agent: str, env: dict[str, str], match: str | None
) -> None:
    provider = agents.get_profile(agent).providers[0]
    req = [AgentRequest(agent, f"{provider}/x")]
    if match is None:
        plan(tasks_dir, tmp_path, req, env=env)
    else:
        with pytest.raises(RunError, match=match):
            plan(tasks_dir, tmp_path, req, env=env)


def test_subscription_auth(
    tasks_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    req = [AgentRequest("claude-code", "anthropic/x")]
    with pytest.raises(RunError, match="CLAUDE_CODE_OAUTH_TOKEN"):
        plan(
            tasks_dir,
            tmp_path,
            req,
            auth="subscription",
            env={"ANTHROPIC_API_KEY": "k"},
        )
    p = plan(
        tasks_dir,
        tmp_path,
        req,
        auth="subscription",
        env={"ANTHROPIC_API_KEY": "k", "CLAUDE_CODE_OAUTH_TOKEN": "tok"},
    )
    job = load_job(p)
    assert job["agents"][0]["env"]["CLAUDE_FORCE_OAUTH"] == "1"
    assert job["n_concurrent_trials"] == 1
    assert "tok" not in p.job_yaml.read_text()

    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    codex = [AgentRequest("codex", "openai/x")]
    with pytest.raises(RunError, match="auth.json"):
        plan(
            tasks_dir,
            tmp_path,
            codex,
            auth="subscription",
            env={"ANTHROPIC_API_KEY": "k"},
        )
    auth_json = tmp_path / "auth.json"
    auth_json.write_text("{}")
    p = plan(
        tasks_dir,
        tmp_path,
        codex,
        auth="subscription",
        env={"ANTHROPIC_API_KEY": "k", "CODEX_AUTH_JSON_PATH": str(auth_json)},
    )
    assert load_job(p)["agents"][0]["env"] == {"CODEX_FORCE_AUTH_JSON": "1"}
    assert any("unverified" in w for w in p.warnings)


def test_judge_key_required(tasks_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(RunError, match="judge.*ANTHROPIC_API_KEY"):
        plan(
            tasks_dir,
            tmp_path,
            [AgentRequest("codex", "openai/x")],
            env={"OPENAI_API_KEY": "k"},
        )


@pytest.mark.parametrize("backend", JUDGE_BACKENDS.values(), ids=lambda b: b.name)
def test_judge_key_and_host_follow_the_judge_model(
    dataset_dir: Path, tmp_path: Path, backend: JudgeBackend
) -> None:
    """`tdb run` requires the built judge's key and records its verifier host."""
    tasks = tmp_path / "tasks"
    build_tasks(
        dataset_dir,
        tasks,
        options=BuildOptions(
            image="tdb-env:test", judge_model=f"{backend.name}/some-model"
        ),
    )
    req = [AgentRequest("claude-code", "anthropic/x")]
    p = plan(tasks, tmp_path, req)
    assert p.manifest.judge_model == f"{backend.name}/some-model"
    assert p.manifest.network_policy.verifier_allowed_hosts == (backend.api_host,)
    assert "sk-test" not in p.job_yaml.read_text()
    with pytest.raises(RunError, match=f"judge.*{backend.key_env}"):
        plan(
            tasks,
            tmp_path,
            req,
            env={k: v for k, v in API_ENV.items() if k != backend.key_env},
        )


@pytest.fixture
def go_tasks_dir(dataset_dir: Path, tmp_path: Path) -> Path:
    out = tmp_path / "go-tasks"
    build_tasks(
        dataset_dir,
        out,
        options=BuildOptions(
            image="tdb-env:test",
            judge_model="opencode-go/grok-4.7",
        ),
    )
    return out


def test_opencode_go_judge_run(go_tasks_dir: Path, tmp_path: Path) -> None:
    req = [AgentRequest("opencode", "opencode-go/grok-4.7")]
    p = plan(go_tasks_dir, tmp_path, req)
    assert p.manifest.network_policy.verifier_allowed_hosts == ("opencode.ai",)
    agent = load_job(p)["agents"][0]
    assert agent["model_api_key_name"] == "OPENCODE_API_KEY"
    assert "sk-test" not in p.job_yaml.read_text()
    with pytest.raises(RunError, match="OPENCODE_API_KEY"):
        plan(
            go_tasks_dir,
            tmp_path,
            req,
            env={k: v for k, v in API_ENV.items() if k != "OPENCODE_API_KEY"},
        )


def test_agent_version_must_match_image(tasks_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(RunError, match="image ships"):
        plan(tasks_dir, tmp_path, [AgentRequest("claude-code", "anthropic/x", "0.0.1")])


@pytest.mark.parametrize("agent", sorted(agents.REFUSED_AGENTS))
def test_refused_agents_explain_why(
    tasks_dir: Path, tmp_path: Path, agent: str
) -> None:
    with pytest.raises(RunError, match="not supported") as info:
        plan(tasks_dir, tmp_path, [AgentRequest(agent, "google/x")])
    assert agents.REFUSED_AGENTS[agent] in str(info.value)


def test_unlisted_agent_refused(tasks_dir: Path, tmp_path: Path) -> None:
    with pytest.raises(RunError, match="Supported agents: claude-code, codex"):
        plan(tasks_dir, tmp_path, [AgentRequest("aider", "openai/x")])


@pytest.mark.parametrize(
    ("agent", "model", "match"),
    [
        ("claude-code", "openai/gpt-6.3-astra", "cannot use 'openai' models"),
        ("codex", "gpt-6.3-astra", "must be <provider>/<model>"),
        ("opencode", "google/gemini-4-neon", "cannot use 'google' models"),
    ],
)
def test_model_provider_must_match_agent(
    tasks_dir: Path, tmp_path: Path, agent: str, model: str, match: str
) -> None:
    with pytest.raises(RunError, match=match):
        plan(tasks_dir, tmp_path, [AgentRequest(agent, model)])


@pytest.mark.parametrize("agent", ["grok-build", "opencode"])
def test_subscription_only_where_harbor_supports_it(
    tasks_dir: Path, tmp_path: Path, agent: str
) -> None:
    provider = agents.get_profile(agent).providers[0]
    with pytest.raises(RunError, match="only --auth api"):
        plan(
            tasks_dir,
            tmp_path,
            [AgentRequest(agent, f"{provider}/x")],
            auth="subscription",
        )


def test_pinned_version_for_setup_installed_agent(
    tasks_dir: Path, tmp_path: Path
) -> None:
    with pytest.raises(RunError, match="tdb pins"):
        plan(tasks_dir, tmp_path, [AgentRequest("grok-build", "xai/x", "0.0.1")])


def test_canary_is_first_task(tasks_dir: Path, tmp_path: Path) -> None:
    p = plan(
        tasks_dir, tmp_path, [AgentRequest("claude-code", "anthropic/x")], canary=True
    )
    tasks = load_job(p)["tasks"]
    assert Path(tasks[0]["path"]).name == "network-canary"
    config = tomllib.loads((Path(tasks[0]["path"]) / "task.toml").read_text())
    assert config["agent"]["allowed_hosts"] == ["api.anthropic.com"]
    assert config["environment"]["allowed_hosts"] == ["api.anthropic.com"]
    assert "clinicaltrials.gov" in config["environment"]["healthcheck"]["command"]
    assert p.manifest.network_policy.canary


def test_canary_uses_setup_hosts(tasks_dir: Path, tmp_path: Path) -> None:
    p = plan(
        tasks_dir, tmp_path, [AgentRequest("grok-build", "xai/grok-4.7")], canary=True
    )
    canary = Path(load_job(p)["tasks"][0]["path"])
    config = tomllib.loads((canary / "task.toml").read_text())
    assert config["agent"]["allowed_hosts"] == ["api.x.ai"]
    assert "x.ai" in config["environment"]["allowed_hosts"]
    # Real agents do not run the agent-phase probe.
    assert (canary / "solution" / "solve.sh").read_text().strip().endswith("echo OK")


def test_pair_parsing() -> None:
    with pytest.raises(RunError):
        parse_agent_pairs(["claude-code"], [])
    with pytest.raises(RunError):
        parse_agent_pairs(["claude-code", "codex"], ["a", "b"], ["1"])


def test_fill_allowed_hosts_requires_markers() -> None:
    with pytest.raises(RunError, match="found 0"):
        fill_allowed_hosts("[environment]\nallowed_hosts = []\n", ["x"], ["x"])
    # Tasks built by tdb 1.0.0 only have the agent marker, in [environment].
    old = "[environment]\nallowed_hosts = []  # tdb:agent-allowed-hosts\n"
    with pytest.raises(RunError, match="rebuild the tasks"):
        fill_allowed_hosts(old, ["x"], ["x"])


def test_harbor_env_prepends_plugin_dir(tasks_dir: Path, tmp_path: Path) -> None:
    p = plan(tasks_dir, tmp_path, [AgentRequest("claude-code", "anthropic/x")])
    plugin = p.manifest.harbor_plugin
    assert plugin is not None
    plugin_dir = str(Path(plugin.path).parent)
    assert harbor_env(plugin, {}) == {"PYTHONPATH": plugin_dir}
    assert harbor_env(plugin, {"PYTHONPATH": "/other"}) == {
        "PYTHONPATH": f"{plugin_dir}{os.pathsep}/other"
    }


def test_plugin_copy_imports_standalone(
    tasks_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The copied module is what Harbor imports: it must load on its own."""
    pytest.importorskip("harbor.agents.installed.base", reason="harbor not installed")
    p = plan(tasks_dir, tmp_path, [AgentRequest("opencode", "opencode-go/x")])
    plugin = p.manifest.harbor_plugin
    assert plugin is not None
    monkeypatch.delitem(sys.modules, plugin.module, raising=False)
    spec = importlib.util.spec_from_file_location(plugin.module, plugin.path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for profile in agents.AGENTS:
        cls = getattr(module, profile.harbor_class)
        assert cls.name() == profile.harbor_name


def test_regrade_command(tmp_path: Path) -> None:
    cmd = regrade_command(tmp_path / "job", tmp_path / "tasks", job_name="r1")
    assert cmd[:3] == ["harbor", "job", "regrade"]
    assert cmd[4:6] == ["-p", str(tmp_path / "tasks")] and cmd.count("-p") == 1
    assert "--job-name" in cmd


def _canary_job(jobs_dir: Path, recorded: Path) -> Path:
    """A job directory whose config records a canary task at `recorded`."""
    job = jobs_dir / "j1"
    job.mkdir(parents=True)
    tasks = [{"path": str(recorded)}, {"path": str(recorded.parent / "task-a")}]
    (job / "config.json").write_text(json.dumps({"tasks": tasks}))
    return job


def test_regrade_adds_the_canary_task_the_job_ran(tmp_path: Path) -> None:
    """Built tasks have no canary task, and Harbor wants one for its trial."""
    canary = tmp_path / "jobs" / "j1.tasks" / CANARY_TASK_ID
    canary.mkdir(parents=True)
    job = _canary_job(tmp_path / "jobs", canary)
    rebuilt = tmp_path / "tasks-v2"
    rebuilt.mkdir()
    cmd = regrade_command(job, rebuilt)
    assert cmd[4:8] == ["-p", str(rebuilt), "-p", str(canary)]

    # Tasks that already hold a canary task are passed alone.
    (rebuilt / CANARY_TASK_ID).mkdir()
    assert regrade_command(job, rebuilt).count("-p") == 1


def test_regrade_finds_the_canary_task_of_a_moved_job(tmp_path: Path) -> None:
    job = _canary_job(tmp_path / "moved", tmp_path / "gone" / CANARY_TASK_ID)
    tasks = tmp_path / "tasks"
    with pytest.raises(RunError, match=r"network canary trial.*j1\.tasks"):
        regrade_command(job, tasks)
    beside = tmp_path / "moved" / "j1.tasks" / CANARY_TASK_ID
    beside.mkdir(parents=True)
    assert regrade_command(job, tasks)[6:8] == ["-p", str(beside)]


def test_cli_regrade_dry_run_with_canary(tmp_path: Path) -> None:
    job = _canary_job(tmp_path / "jobs", tmp_path / "gone" / CANARY_TASK_ID)
    args = ["regrade", str(job), "--tasks", str(tmp_path / "tasks"), "--dry-run"]
    r = CliRunner().invoke(app, args)
    assert r.exit_code == 1 and "network canary trial" in r.output
    (tmp_path / "jobs" / "j1.tasks" / CANARY_TASK_ID).mkdir(parents=True)
    r = CliRunner().invoke(app, args)
    assert r.exit_code == 0 and r.output.count(" -p ") == 2


def test_job_yaml_parses_with_harbor_jobconfig(tasks_dir: Path, tmp_path: Path) -> None:
    harbor_config = pytest.importorskip(
        "harbor.models.job.config", reason="harbor not installed"
    )
    p = plan(
        tasks_dir, tmp_path, [AgentRequest("claude-code", "anthropic/x")], n_attempts=3
    )
    # Harbor warns about keys of an earlier schema instead of rejecting them.
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        config = harbor_config.JobConfig.model_validate(load_job(p))
    assert config.n_samples == 3
    assert config.agents[0].kwargs["disable_web_search"] is True
    assert config.agents[0].extra_allowed_hosts == ["api.anthropic.com"]


@pytest.mark.parametrize(
    ("profile", "level"),
    [(a, lv) for a in agents.AGENTS for lv in (None, *a.effort.levels)],
    ids=lambda x: x if isinstance(x, str) else getattr(x, "name", "default"),
)
def test_agent_kwargs_pass_harbor_preflight(
    tasks_dir: Path,
    tmp_path: Path,
    profile: agents.AgentProfile,
    level: str | None,
    monkeypatch: pytest.MonkeyPatch,
    host_keys: None,
) -> None:
    """Harbor rejects unknown or invalid kwargs before any trial starts.

    Run with every effort level so `Effort.levels` never drifts from the
    Literal in Harbor's agent options. The preflight also checks that the
    key of the model's provider is set.
    """
    harbor_config = pytest.importorskip(
        "harbor.models.job.config", reason="harbor not installed"
    )
    factory = pytest.importorskip("harbor.agents.factory")
    model = f"{profile.providers[0]}/x"
    p = plan(tasks_dir, tmp_path, [AgentRequest(profile.name, model, effort=level)])
    config = harbor_config.JobConfig.model_validate(load_job(p))
    # Harbor resolves `import_path` with a plain import: the plugin copy must
    # be importable from the PYTHONPATH `tdb run` sets.
    monkeypatch.syspath_prepend(p.env["PYTHONPATH"])
    monkeypatch.delitem(sys.modules, "tdb_harbor_agents", raising=False)
    agent_class = factory.AgentFactory.get_agent_class_from_config(config.agents[0])
    assert agent_class.__module__ == "tdb_harbor_agents"
    assert agent_class.__name__ == profile.harbor_class
    assert agent_class.name() == profile.harbor_name
    factory.AgentFactory.run_preflight(config.agents[0])
    if level is not None:
        assert config.agents[0].kwargs[profile.effort.kwarg] == level


@requires_docker
@pytest.mark.parametrize(
    ("profile", "provider"),
    [(a, p) for a in agents.AGENTS for p in a.providers],
    ids=lambda x: x if isinstance(x, str) else x.name,
)
def test_harbor_allows_only_the_host_table(
    tasks_dir: Path,
    tmp_path: Path,
    profile: agents.AgentProfile,
    provider: str,
    monkeypatch: pytest.MonkeyPatch,
    host_keys: None,
) -> None:
    """Harbor's network plan for a run is tdb's, whatever the host exports.

    Harbor adds the host of the inference endpoint it resolves for an agent
    to the agent phase, and it resolves endpoints from `*_BASE_URL` variables
    on the host too. The `extra_allowed_hosts` that `tdb run` writes switch
    that off; without them the stray host below would be allowed. Harbor
    builds the trial (no container starts) only where Docker can enforce an
    allowlist.
    """
    harbor_job = pytest.importorskip(
        "harbor.models.job.config", reason="harbor not installed"
    )
    harbor_trial = importlib.import_module("harbor.models.trial.config")
    trial_module = importlib.import_module("harbor.trial.trial")
    for name in ("ANTHROPIC", "OPENAI", "XAI"):
        monkeypatch.setenv(f"{name}_BASE_URL", "https://proxy.example/v1")
    p = plan(tasks_dir, tmp_path, [AgentRequest(profile.name, f"{provider}/x")])
    monkeypatch.syspath_prepend(p.env["PYTHONPATH"])
    monkeypatch.delitem(sys.modules, "tdb_harbor_agents", raising=False)
    job = harbor_job.JobConfig.model_validate(load_job(p))
    (task,) = load_job(p)["tasks"]
    hosts = agents.api_hosts(profile, "api", provider)

    def agent_phase(agent_config: Any) -> list[str]:
        trial_config = harbor_trial.TrialConfig(
            task=harbor_trial.TaskConfig(path=Path(task["path"])),
            trials_dir=tmp_path / "trials",
            agent=agent_config,
            environment=job.environment,
            verifier=job.verifier,
        )
        try:
            trial = asyncio.run(trial_module.Trial.create(trial_config))
        except ValueError as exc:
            if "is not supported by" in str(exc):
                pytest.skip(f"Docker here cannot enforce an allowlist: {exc}")
            raise
        network = trial._network_plan(None)
        assert network.agent_phase.network_mode.value == "allowlist"
        return list(network.agent_phase.allowed_hosts)

    assert agent_phase(job.agents[0]) == list(hosts)
    unpinned = job.agents[0].model_copy(update={"extra_allowed_hosts": []})
    assert agent_phase(unpinned) == [*hosts, "proxy.example"]
