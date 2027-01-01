"""Agents `tdb run` can launch closed book, and why others are refused.

This module is the one place to edit when adding, changing, or removing an
agent. Each `AgentProfile` in `AGENTS` records everything `tdb run` needs:

- the model providers the agent may call (the `provider/` prefix of
  `--model`, from `trialdesignbench.providers.PROVIDERS`), which fix the
  API key variable and the API host for `--auth api`;
- optional subscription login for `--auth subscription`;
- the pinned CLI version (an `ImagePins` field) and whether the CLI is
  preinstalled in the image or installed by Harbor during agent setup. In
  the latter case `setup_hosts` are reachable during setup only;
- the Harbor kwargs and env vars that disable web tools and nonessential
  traffic, and the disabled tool names recorded for provenance;
- how `--effort` reaches the agent (`Effort`): the Harbor kwarg that carries
  the reasoning effort level and the levels it accepts;
- the class in `trialdesignbench.harbor_agents` that `tdb run` launches
  through Harbor's `import_path` (`harbor_class`): Harbor's adapter for the
  agent with the instruction kept off exec argv and env, see that module;
- the name Harbor gives that adapter (`harbor_name`), which is what a trial's
  `result.json` records. It usually equals the agent's name here; OpenCode is
  `opencode` in TrialDesignBench and `opencode-v2` in Harbor, which keeps
  its adapter for OpenCode 1.x under `opencode`.

Harbor agents that are not in `AGENTS` are refused; `REFUSED_AGENTS` explains
why for the notable ones. To add an agent, check its Harbor adapter (for
example `harbor agent schema <name>`) for how it installs, authenticates, and
exposes web tools, pin its version in `ImagePins`, add a profile here, and
confirm the hosts with `tdb env check --canary --agent <name>` and a smoke
run before marking them verified.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from trialdesignbench import environment
from trialdesignbench.providers import PROVIDERS, split_model

AuthMode = Literal["api", "subscription"]

HOST_TABLE_VERSION = "3"

HARBOR_PLUGIN_MODULE = "tdb_harbor_agents"
"""Module name under which `tdb run` exposes `trialdesignbench/harbor_agents.py`
to the `harbor` process (a copy beside the task copies, on `PYTHONPATH`)."""


class AgentError(ValueError):
    """Raised when an agent, model, or credential cannot be used closed book."""


@dataclass(frozen=True)
class Subscription:
    """Subscription (OAuth) login supported by an agent's Harbor adapter."""

    hosts: tuple[str, ...]
    env: Mapping[str, str]
    """Agent env flags that make Harbor use the login instead of an API key."""
    token_env: str | None = None
    """Host variable holding a login token."""
    file_env: str | None = None
    """Host variable naming a credential file."""
    default_file: str | None = None
    """Credential file used when `file_env` is unset (`~` is the home dir)."""
    how: str = ""
    verified: bool = False
    note: str = ""


EFFORT_LEVELS: tuple[str, ...] = (
    "none",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
"""Canonical reasoning effort levels, lowest to highest. Every agent accepts a
subset (`Effort.levels`), and every model a subset of that."""

DEFAULT_EFFORT = "default"
"""`--effort` value that leaves the harness default in place (no kwarg)."""


@dataclass(frozen=True)
class Effort:
    """How `--effort` sets an agent's reasoning effort through Harbor."""

    kwarg: str
    """Harbor kwarg carrying the level (see `harbor agent schema <name>`)."""
    levels: tuple[str, ...]
    """Levels the kwarg accepts, lowest to highest. Harbor validates these
    where its adapter enumerates them; for free-string kwargs the check here
    is the only one before the trial runs."""
    how: str
    """What Harbor turns the kwarg into."""
    note: str = ""
    """Default behavior and what happens with a level the model lacks."""
    legacy_kwargs: tuple[str, ...] = ()
    """Kwargs that carried the level in jobs earlier versions wrote; `tdb
    report` still reads them."""


@dataclass(frozen=True)
class AgentProfile:
    """How to run one Harbor agent closed book."""

    name: str
    """The agent's name in TrialDesignBench: `tdb run --agent`, manifests,
    and reports."""
    title: str
    providers: tuple[str, ...]
    version_pin: str
    """`ImagePins` field holding the pinned CLI version."""
    preinstalled: bool
    """True when the image ships the CLI and Harbor skips its install."""
    effort: Effort
    """How `--effort` reaches the agent."""
    harbor_class: str
    """Class in `trialdesignbench.harbor_agents` launched through Harbor's
    `import_path`: Harbor's adapter for the agent with the instruction kept
    off exec argv and env."""
    harbor_name: str
    """Harbor's name for that adapter, which a trial's `result.json` records
    (`agent_info.name`); `tdb report` maps it back to `name`."""
    setup_hosts: tuple[str, ...] = ()
    """Hosts Harbor's install step needs; reachable during agent setup only."""
    kwargs: Mapping[str, Any] = field(default_factory=dict)
    """Closed-book kwargs for Harbor's adapter. Every profile sets Harbor's
    shared `disable_web_search` and adds what only its CLI understands."""
    env: Mapping[str, str] = field(default_factory=dict)
    """Closed-book variables for the CLI (`agents[].env`)."""
    disabled_tools: tuple[str, ...] = ()
    """The CLI's names for the web tools those settings turn off; the
    grader's trajectory scan flags each of them."""
    subscription: Subscription | None = None
    verified: bool = False
    """True when the API and setup hosts were confirmed by the canary and a
    smoke run."""
    note: str = ""

    @property
    def version(self) -> str:
        return str(getattr(environment.PINS, self.version_pin))

    @property
    def image_label(self) -> str:
        """Image label recording the pinned version (see the Dockerfile)."""
        return f"{environment.LABEL_PREFIX}.{self.name}-version"


_CLAUDE_CODE_DENIED = ("WebSearch", "WebFetch")
_OPENCODE_DENIED = ("websearch", "webfetch")
# Ubuntu apt mirrors of the image (ports.ubuntu.com serves arm64).
_APT_HOSTS = ("archive.ubuntu.com", "security.ubuntu.com", "ports.ubuntu.com")

AGENTS: tuple[AgentProfile, ...] = (
    AgentProfile(
        name="claude-code",
        title="Claude Code",
        providers=("anthropic",),
        version_pin="claude_code_version",
        preinstalled=True,
        effort=Effort(
            kwarg="reasoning_effort",
            levels=("low", "medium", "high", "xhigh", "max"),
            how="`claude --effort <level>`",
            note="unset, the CLI uses the model's default level (`high` for "
            "most models). A level the model does not support runs as the "
            "highest supported level at or below it; a value outside the list "
            "is ignored with a warning, so it is refused here.",
        ),
        harbor_class="ClaudeCode",
        harbor_name="claude-code",
        kwargs={
            "disable_web_search": True,
            "config": {"permissions": {"deny": list(_CLAUDE_CODE_DENIED)}},
        },
        env={
            "DISABLE_TELEMETRY": "1",
            "DISABLE_ERROR_REPORTING": "1",
            "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        },
        disabled_tools=_CLAUDE_CODE_DENIED,
        subscription=Subscription(
            hosts=("api.anthropic.com",),
            env={"CLAUDE_FORCE_OAUTH": "1"},
            token_env="CLAUDE_CODE_OAUTH_TOKEN",
            how="create a token with `claude setup-token` (Pro, Max, Team, or "
            "Enterprise plan)",
            note="add any OAuth token refresh host observed in a smoke run",
        ),
        verified=True,
    ),
    AgentProfile(
        name="codex",
        title="Codex CLI",
        providers=("openai",),
        version_pin="codex_version",
        preinstalled=True,
        effort=Effort(
            kwarg="reasoning_effort",
            levels=EFFORT_LEVELS,
            how="`codex -c model_reasoning_effort=<level>`",
            note="unset, Codex uses its default (`medium`). The value is sent "
            "to the API as `reasoning.effort`, which enumerates exactly these "
            "levels; a level the model does not support fails the request "
            "and the trial.",
        ),
        harbor_class="Codex",
        harbor_name="codex",
        kwargs={"disable_web_search": True},
        disabled_tools=("web_search",),
        subscription=Subscription(
            hosts=("chatgpt.com", "auth.openai.com"),
            env={"CODEX_FORCE_AUTH_JSON": "1"},
            file_env="CODEX_AUTH_JSON_PATH",
            default_file="~/.codex/auth.json",
            how="sign in with `codex login` (ChatGPT Plus, Pro, Business, or "
            "Enterprise plan)",
            note="auth.openai.com is the expected token refresh host; confirm "
            "by smoke test",
        ),
        verified=True,
    ),
    AgentProfile(
        name="grok-build",
        title="Grok Build",
        providers=("xai",),
        version_pin="grok_build_version",
        preinstalled=False,
        # Harbor's install runs `apt-get install ca-certificates` and x.ai's
        # installer on every setup.
        setup_hosts=(*_APT_HOSTS, "x.ai"),
        effort=Effort(
            kwarg="reasoning_effort",
            levels=EFFORT_LEVELS,
            how="`grok --reasoning-effort <level>`",
            note="unset, grok uses the model's default (`high` on grok-4.x). "
            "A model accepts only the levels its menu advertises (grok-4.7: "
            "low, medium, high, xhigh); reasoning cannot be disabled.",
        ),
        harbor_class="GrokBuild",
        harbor_name="grok-build",
        # The image also pins these in /etc/grok/requirements.toml.
        kwargs={
            "disable_web_search": True,
            "grok_config": {"features": {"web_fetch": False}},
        },
        disabled_tools=("web_search", "web_fetch"),
        verified=True,
    ),
    AgentProfile(
        name="opencode",
        title="OpenCode",
        providers=("anthropic", "openai", "xai", "opencode-go"),
        version_pin="opencode_version",
        preinstalled=True,
        effort=Effort(
            kwarg="reasoning_effort",
            levels=EFFORT_LEVELS,
            how="`opencode run --model <provider>/<model>#<level>`",
            note="unset, OpenCode sends no effort and the provider default "
            "applies. A level is a variant of the model in the catalog bundled "
            "with the pinned CLI, and models differ in the variants they "
            "define; OpenCode fails the run at its first step (`Variant "
            "unavailable`) for a level the model lacks.",
            legacy_kwargs=("variant",),
        ),
        harbor_class="OpenCode",
        harbor_name="opencode-v2",
        # The image also pins the denies in /etc/opencode/opencode.json.
        kwargs={
            "disable_web_search": True,
            "opencode_config": {
                "permissions": [
                    {"action": tool, "resource": "*", "effect": "deny"}
                    for tool in _OPENCODE_DENIED
                ],
            },
        },
        env={
            "OPENCODE_DISABLE_MODELS_FETCH": "1",
            "OPENCODE_DISABLE_CLAUDE_CODE": "1",
        },
        disabled_tools=_OPENCODE_DENIED,
        verified=True,
    ),
)

REFUSED_AGENTS: Mapping[str, str] = {
    "antigravity-sdk": (
        "Harbor's runner enables every Antigravity SDK tool, including "
        "search_web and read_url_content, and offers no option to disable them"
    ),
    "antigravity-cli": (
        "Harbor's adapter rewrites the Antigravity CLI settings on every run "
        "and offers no option to disable its web search tool"
    ),
    "kimi-code": (
        "Harbor records no ATIF trajectory for it, so the grader cannot "
        "verify closed book and every trial would score 0"
    ),
    "muse-code": (
        "Harbor records no ATIF trajectory for it (every trial would score "
        "0), it has no documented way to disable its web tools, and Harbor "
        "cannot pin its version"
    ),
}

_BY_NAME: Mapping[str, AgentProfile] = {a.name: a for a in AGENTS}
_BY_HARBOR_NAME: Mapping[str, AgentProfile] = {a.harbor_name: a for a in AGENTS}


def supported_names() -> tuple[str, ...]:
    return tuple(_BY_NAME)


def get_profile(name: str) -> AgentProfile:
    """The profile for a Harbor agent name, or `AgentError` with the reason."""
    if name in _BY_NAME:
        return _BY_NAME[name]
    supported = ", ".join(_BY_NAME)
    if name in REFUSED_AGENTS:
        raise AgentError(
            f"{name} is not supported: {REFUSED_AGENTS[name]}. "
            f"Supported agents: {supported}"
        )
    raise AgentError(f"agent {name!r} is not supported. Supported agents: {supported}")


def name_from_harbor(harbor_name: str) -> str:
    """The agent's name here for the adapter name in a trial's `result.json`.

    Names of no current adapter are returned unchanged: jobs of agents that
    are not in `AGENTS`, and of adapters an earlier version launched (Harbor's
    `opencode`, the OpenCode 1.x adapter, which was and is `opencode` here).
    """
    profile = _BY_HARBOR_NAME.get(harbor_name)
    return profile.name if profile is not None else harbor_name


def import_path(profile: AgentProfile) -> str:
    """Harbor `import_path` of the agent class `tdb run` launches.

    `tdb run` writes this instead of Harbor's agent `name`: Harbor prefers a
    valid `name` over `import_path`, which would skip the plugin.
    """
    return f"{HARBOR_PLUGIN_MODULE}:{profile.harbor_class}"


def model_provider(profile: AgentProfile, model: str) -> str:
    """The provider prefix of `model`, which must be one the agent may call."""
    try:
        prefix, _ = split_model(model)
    except ValueError as exc:
        raise AgentError(
            f"--model for {profile.name} must be <provider>/<model> with "
            f"provider one of {', '.join(profile.providers)}; got {model!r}"
        ) from exc
    if prefix not in profile.providers:
        raise AgentError(
            f"{profile.name} cannot use {prefix!r} models closed book; "
            f"providers: {', '.join(profile.providers)}"
        )
    return prefix


def api_hosts(profile: AgentProfile, auth: AuthMode, provider: str) -> tuple[str, ...]:
    """Model API hosts the agent reaches during `agent.run()`."""
    if auth == "api":
        return (PROVIDERS[provider].host,)
    if profile.subscription is None:
        raise AgentError(f"{profile.name} supports only --auth api")
    return profile.subscription.hosts


def hosts_verified(profile: AgentProfile, auth: AuthMode) -> tuple[bool, str]:
    """Whether the host list for this agent and auth mode was smoke tested."""
    if auth == "subscription" and profile.subscription is not None:
        return profile.subscription.verified, profile.subscription.note
    note = profile.note or (
        f"confirm with `tdb env check --canary --agent {profile.name}` and a smoke run"
    )
    return profile.verified, note


def effort_kwargs(profile: AgentProfile, level: str | None) -> dict[str, str]:
    """Harbor kwargs for a reasoning effort level.

    `None` or `DEFAULT_EFFORT` leave the harness default in place and return
    no kwargs. Any other level must be one the agent accepts; this check runs
    before launch because Claude Code silently ignores a level it does not
    know.
    """
    if level is None or level == DEFAULT_EFFORT:
        return {}
    if level not in profile.effort.levels:
        raise AgentError(
            f"{profile.name} does not accept --effort {level!r}; levels: "
            f"{', '.join(profile.effort.levels)} (or {DEFAULT_EFFORT})"
        )
    return {profile.effort.kwarg: level}


def effort_from_kwargs(agent: str, kwargs: Mapping[str, Any]) -> str | None:
    """The reasoning effort level in a Harbor agent config, if one was set.

    Used by `tdb report` to read the level back from each trial's
    `result.json`; `None` for the harness default or an unknown agent.
    """
    profile = _BY_NAME.get(agent)
    if profile is None:
        return None
    for kwarg in (profile.effort.kwarg, *profile.effort.legacy_kwargs):
        if kwargs.get(kwarg) is not None:
            return str(kwargs[kwarg])
    return None


@dataclass(frozen=True)
class AgentAuth:
    """How a run's host credential reaches the agent: names, never values."""

    env: Mapping[str, str] = field(default_factory=dict)
    """Entries for `agents[].env` that select the credential in Harbor's
    adapter (subscription modes)."""
    key_name: str | None = None
    """Host variable for `agents[].model_api_key_name`; `None` leaves the
    choice to Harbor's mapping for the provider."""


def resolve_auth(
    profile: AgentProfile,
    auth: AuthMode,
    provider: str,
    env: Mapping[str, str],
) -> AgentAuth:
    """Check the host credentials and say how Harbor passes them on.

    Harbor's adapters read API keys and tokens from the host environment
    themselves; only the names are checked here, and values are never
    copied into `job.yaml`. For a provider Harbor cannot map
    (`Provider.harbor_credential`) the key variable is named to Harbor,
    which then passes that variable and no other.
    """
    if auth == "api":
        spec = PROVIDERS[provider]
        if not env.get(spec.key_env):
            raise AgentError(
                f"--auth api for {profile.name} with {provider} models requires "
                f"{spec.key_env} in the environment"
            )
        return AgentAuth(key_name=None if spec.harbor_credential else spec.key_env)
    sub = profile.subscription
    if sub is None:
        raise AgentError(
            f"{profile.name} supports only --auth api through Harbor; "
            f"export {PROVIDERS[provider].key_env}"
        )
    if sub.token_env and not env.get(sub.token_env):
        raise AgentError(
            f"--auth subscription for {profile.name} requires {sub.token_env} "
            f"({sub.how})"
        )
    if sub.default_file or sub.file_env:
        explicit = env.get(sub.file_env) if sub.file_env else None
        path = Path(explicit or os.path.expanduser(sub.default_file or ""))
        if not path.is_file():
            alt = f" or set {sub.file_env}" if sub.file_env else ""
            raise AgentError(
                f"--auth subscription for {profile.name} requires a credential "
                f"file at {path} ({sub.how}){alt}"
            )
    return AgentAuth(env=dict(sub.env))
