"""Tests for `trialdesignbench.harbor_agents`, the Harbor plugin that keeps the
rendered instruction off exec argv and env.

They run against the installed Harbor (the dev group pins it) and are skipped
without it, so they double as the contract check to repeat before bumping the
Harbor pin: every adapter `tdb run` launches must deliver a large instruction
through a file. The fake environment records every exec call and upload, like
Harbor's own adapter tests do with `AsyncMock`.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import re
import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from trialdesignbench import agents, environment

pytest.importorskip("harbor.agents.installed.base", reason="harbor not installed")
harbor_agents = importlib.import_module("trialdesignbench.harbor_agents")

REMOTE = harbor_agents.REMOTE_INSTRUCTION_PATH.as_posix()
MAX_ARG_STRLEN = 131072
"""Linux cap on one argv or environment string (32 pages)."""

API_ENV = {
    "ANTHROPIC_API_KEY": "sk-test",
    "OPENAI_API_KEY": "sk-test",
    "XAI_API_KEY": "sk-test",
    "OPENCODE_API_KEY": "sk-test",
}
PROVIDER_MODELS = {
    "anthropic": "anthropic/claude-haiku-5-5",
    "openai": "openai/gpt-6.3-astra",
    "xai": "xai/grok-4.7",
    "opencode-go": "opencode-go/grok-4.7",
}
MODELS = {
    "claude-code": PROVIDER_MODELS["anthropic"],
    "codex": PROVIDER_MODELS["openai"],
    "grok-build": PROVIDER_MODELS["xai"],
    "opencode": PROVIDER_MODELS["opencode-go"],
}
LAUNCH_MARKER = {
    "claude-code": "claude --verbose ",
    "codex": "codex exec ",
    "grok-build": "grok --no-auto-update",
    "opencode": " run --standalone ",
}
HARBOR_INSTRUCTION_FILE = re.compile(r"/tmp/[a-z0-9-]+-instruction-[0-9a-f]{32}\.txt")
"""Where Harbor's own file transport uploads the instruction."""
PROFILES = pytest.mark.parametrize("profile", agents.AGENTS, ids=lambda a: a.name)


def large_instruction(size: int = 300_000) -> str:
    """An instruction past the exec limit with shell-hostile content and a
    trailing newline, like the ones `tdb build` writes."""
    head = (
        "# Instruction\n\nQuotes ' and \" and `backticks`, $DOLLAR ${braces} "
        "backslash \\ percent %s %x, tabs\t, unicode é 中文 — done.\n\n"
    )
    filler = "Protocol section text. " * 40 + "\n"
    body = head
    while len(body.encode()) < size:
        body += filler
    return body + "\n"


@dataclass
class ExecCall:
    command: str
    env: dict[str, str]
    user: str | int | None


@dataclass
class ExecResult:
    return_code: int = 0
    stdout: str = ""
    stderr: str = ""


@dataclass
class FakeEnvironment:
    """Records what Harbor would run; uploads are read at call time because
    the temporary files are deleted right after uploading."""

    default_user: str = "agent"
    calls: list[ExecCall] = field(default_factory=list)
    uploads: dict[str, bytes] = field(default_factory=dict)
    modes: dict[str, int] = field(default_factory=dict)

    async def exec(
        self,
        command: str,
        cwd: str | None = None,
        env: dict[str, str] | None = None,
        timeout_sec: int | None = None,
        user: str | int | None = None,
    ) -> ExecResult:
        self.calls.append(ExecCall(command, dict(env or {}), user))
        # Harbor's Codex adapter asks the container for the agent's uid/gid.
        stdout = (
            "\nCODEX_RUNTIME_ID 1001 1001\n" if "CODEX_RUNTIME_ID" in command else ""
        )
        return ExecResult(stdout=stdout)

    async def upload_file(self, source_path: Path | str, target_path: str) -> None:
        source = Path(source_path)
        self.uploads[target_path] = source.read_bytes()
        self.modes[target_path] = source.stat().st_mode & 0o777

    def launch(self, marker: str) -> ExecCall:
        hits = [c for c in self.calls if marker in c.command]
        assert len(hits) == 1, [c.command[:80] for c in self.calls]
        return hits[0]

    def instruction_files(self, instruction: str) -> list[str]:
        """Remote paths that received exactly the instruction."""
        return [p for p, data in self.uploads.items() if data == instruction.encode()]


def make_agent(
    profile: agents.AgentProfile,
    logs_dir: Path,
    *,
    model: str | None = None,
    **extra: Any,
) -> Any:
    """The plugin class, configured the way `tdb run` writes it in `job.yaml`."""
    cls = getattr(harbor_agents, profile.harbor_class)
    model = model or MODELS[profile.name]
    provider = agents.model_provider(profile, model)
    kwargs = {"version": profile.version, **profile.kwargs, **extra}
    return cls(
        logs_dir=logs_dir,
        model_name=model,
        model_api_key_name=agents.resolve_auth(
            profile, "api", provider, API_ENV
        ).key_name,
        extra_env=dict(profile.env),
        **kwargs,
    )


def run(agent: Any, instruction: str, env: FakeEnvironment) -> None:
    """Run the agent the way a Harbor trial does under an allowlist."""

    async def trial() -> None:
        # Harbor applies its own rule for restricted networks before a run;
        # the profiles' explicit `disable_web_search` leaves it nothing to do.
        await agent.set_web_tools_disabled(True, env)
        await agent.run(instruction, env, context=None)

    asyncio.run(trial())


@pytest.fixture(autouse=True)
def api_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in API_ENV.items():
        monkeypatch.setenv(key, value)


@PROFILES
def test_instruction_stays_off_argv_and_env(
    profile: agents.AgentProfile, tmp_path: Path
) -> None:
    """A 300 kB instruction reaches every agent through one uploaded file."""
    instruction = large_instruction()
    assert len(instruction.encode()) > MAX_ARG_STRLEN
    env = FakeEnvironment()
    run(make_agent(profile, tmp_path / "logs"), instruction, env)

    quoted = shlex.quote(instruction)
    for call in env.calls:
        assert instruction not in call.command and quoted not in call.command
        assert len(call.command.encode()) < MAX_ARG_STRLEN // 4
        for value in call.env.values():
            assert value != instruction
            assert len(value.encode()) < MAX_ARG_STRLEN // 4
    # Uploaded byte for byte, once, where the launch command reads it (Harbor
    # may upload its own settings files as well).
    (path,) = env.instruction_files(instruction)
    assert path in env.launch(LAUNCH_MARKER[profile.name]).command


@pytest.mark.parametrize("name", ["claude-code", "codex", "opencode"])
def test_harbor_file_transport_passes_through(name: str, tmp_path: Path) -> None:
    """Harbor's own transport is left alone: the CLI reads its stdin from the
    file Harbor uploaded, and the plugin uploads nothing."""
    instruction = "Reply with OK.\n"
    env = FakeEnvironment()
    run(make_agent(agents.get_profile(name), tmp_path), instruction, env)
    (path,) = env.instruction_files(instruction)
    assert HARBOR_INSTRUCTION_FILE.fullmatch(path)
    assert REMOTE not in env.uploads
    assert f"<{path}" in env.launch(LAUNCH_MARKER[name]).command


def test_grok_build_reads_the_prompt_file(tmp_path: Path) -> None:
    instruction = "Reply with OK.\n"
    env = FakeEnvironment()
    run(make_agent(agents.get_profile("grok-build"), tmp_path), instruction, env)
    assert env.instruction_files(instruction) == [REMOTE]
    assert env.modes[REMOTE] == 0o644  # root uploads it; the agent user reads it
    launch = env.launch("grok --no-auto-update")
    assert "--single" not in launch.command
    # grok's stdin stays /dev/null: the prompt comes from the file.
    assert f"--prompt-file {REMOTE} " in launch.command.split("</dev/null &")[0]


def written_opencode_config(env: FakeEnvironment) -> dict[str, Any]:
    """The `opencode.json` Harbor writes before launching OpenCode."""
    (call,) = [c for c in env.calls if c.command.endswith("/opencode/opencode.json")]
    quoted = call.command.split("printf '%s\\n' ", 1)[1].rsplit(" > ", 1)[0]
    config: dict[str, Any] = json.loads(shlex.split(quoted)[0])
    return config


def test_closed_book_settings_reach_the_cli(tmp_path: Path) -> None:
    """The profiles' closed-book kwargs become what each CLI understands."""
    envs = {}
    for profile in agents.AGENTS:
        envs[profile.name] = env = FakeEnvironment()
        run(make_agent(profile, tmp_path / profile.name), "Reply with OK.\n", env)

    def launch(name: str) -> str:
        return envs[name].launch(LAUNCH_MARKER[name]).command

    assert "--disallowedTools WebSearch,WebFetch " in launch("claude-code")
    assert "-c web_search=disabled" in launch("codex")
    grok_config = "\n".join(c.command for c in envs["grok-build"].calls)
    assert "disable_web_search = true" in grok_config
    assert "web_fetch = false" in grok_config
    opencode = agents.get_profile("opencode")
    config = written_opencode_config(envs["opencode"])
    # Harbor appends a hard deny per web tool to the profile's own config.
    assert config["policies"] == [
        {"action": "tool.use", "resource": f"{tool}:*", "effect": "deny"}
        for tool in opencode.disabled_tools
    ]
    overlay = opencode.kwargs["opencode_config"]
    assert {k: config[k] for k in overlay} == overlay


@pytest.mark.parametrize(
    ("profile", "provider"),
    [(a, p) for a in agents.AGENTS for p in a.providers],
    ids=lambda v: v if isinstance(v, str) else v.name,
)
def test_only_the_providers_key_reaches_the_agent(
    profile: agents.AgentProfile, provider: str, tmp_path: Path
) -> None:
    """With every provider's key on the host, the agent gets its model's."""
    env = FakeEnvironment()
    agent = make_agent(profile, tmp_path, model=PROVIDER_MODELS[provider])
    run(agent, "Reply with OK.\n", env)
    keys = {p.key_env for p in agents.PROVIDERS.values()}
    passed = {name for call in env.calls for name in call.env} & keys
    assert passed == {agents.PROVIDERS[provider].key_env}


@PROFILES
def test_effort_reaches_the_launch(
    profile: agents.AgentProfile, tmp_path: Path
) -> None:
    level = profile.effort.levels[-1]
    env = FakeEnvironment()
    agent = make_agent(profile, tmp_path, **agents.effort_kwargs(profile, level))
    run(agent, "Reply with OK.\n", env)
    launch = env.launch(LAUNCH_MARKER[profile.name])
    expected = {
        "claude-code": f"--effort {level}",
        "codex": f"model_reasoning_effort={level}",
        "grok-build": f"--reasoning-effort {level}",
        "opencode": "--model=" + shlex.quote(f"{MODELS['opencode']}#{level}") + " ",
    }[profile.name]
    assert expected in launch.command


def test_prompt_template_is_rendered_once(tmp_path: Path) -> None:
    template = tmp_path / "template.j2"
    template.write_text("PREFIX {{ instruction }} SUFFIX")
    env = FakeEnvironment()
    agent = make_agent(
        agents.get_profile("grok-build"),
        tmp_path / "logs",
        prompt_template_path=str(template),
    )
    run(agent, "Reply with OK.\n", env)
    assert env.uploads[REMOTE] == b"PREFIX Reply with OK.\n SUFFIX"


def test_commands_without_the_instruction_pass_through(tmp_path: Path) -> None:
    agent = make_agent(agents.get_profile("grok-build"), tmp_path)
    agent._tdb_instruction = "Reply with OK.\n"
    env = FakeEnvironment()
    command = asyncio.run(
        agent._tdb_relocate(env, "mkdir -p /x", {"GROK_LOG_FILE": "/x"})
    )
    assert command == "mkdir -p /x"
    assert not env.uploads


@pytest.mark.parametrize(
    ("name", "command", "env"),
    [
        # Grok Build with the instruction twice.
        ("grok-build", "grok --single {q} --single {q} </dev/null", {}),
        # Grok Build with the instruction where the rule does not expect it.
        ("grok-build", "grok --prompt {q} </dev/null", {}),
        # The other adapters have a file transport; no argv rule exists.
        ("claude-code", "claude --print {q}", {}),
        ("codex", "codex exec -- {q} 2>&1 </dev/null", {}),
        ("opencode-v2", "opencode run -- {q} 2>&1 </dev/null", {}),
        # No rule relocates an environment variable.
        ("claude-code", 'printf %s "$PROMPT" | claude --print', {"PROMPT": "{i}"}),
    ],
)
def test_unknown_launch_shapes_fail_loudly(
    name: str, command: str, env: dict[str, str], tmp_path: Path
) -> None:
    profile = next(a for a in agents.AGENTS if a.harbor_name == name)
    agent = make_agent(profile, tmp_path)
    instruction = agent._tdb_instruction = "Reply with OK.\n"
    quoted = shlex.quote(instruction)
    fake = FakeEnvironment()
    with pytest.raises(harbor_agents.InstructionTransportError, match=name):
        asyncio.run(
            agent._tdb_relocate(
                fake,
                command.format(q=quoted),
                {k: v.format(i=instruction) for k, v in env.items()},
            )
        )
    assert not fake.uploads


def test_plugin_classes_follow_the_registry() -> None:
    for profile in agents.AGENTS:
        cls = getattr(harbor_agents, profile.harbor_class)
        # Harbor records this name in `result.json`; `tdb report` maps it back.
        assert cls.name() == profile.harbor_name
        assert issubclass(cls, harbor_agents.FileInstructionMixin)
    assert environment.PINS  # the plugin itself never imports the package
