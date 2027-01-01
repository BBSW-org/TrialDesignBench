"""Registry of Harbor agents supported by `tdb run` and unsupported agents.

Edit this module to add, update, or remove an agent. Each `AgentProfile` in
`AGENTS` specifies the metadata `tdb run` requires:

- Allowed model providers (the `<provider>/` prefix of `--model`, defined in
  `trialdesignbench.providers.PROVIDERS`), which determine the API key variable
  and egress host for `--auth api`.
- Optional subscription authentication for `--auth subscription`.
- The pinned CLI version (`ImagePins` field) and whether the CLI is
  preinstalled in the image or installed by Harbor during setup (in which case
  `setup_hosts` are reachable during setup only).
- Harbor kwargs and environment variables that disable web tools and
  nonessential traffic, plus the disabled tool names recorded for provenance.
- Reasoning effort mapping (`Effort`), including the Harbor kwarg and accepted
  levels.
- The plugin class in `trialdesignbench.harbor_agents` launched through
  Harbor's `import_path` (`harbor_class`), keeping instructions off exec
  arguments and environment variables.
- Harbor's adapter name (`harbor_name`), recorded in each trial's
  `result.json`. This usually matches `name`, except OpenCode uses `opencode`
  in TrialDesignBench and `opencode-v2` in Harbor (which keeps `opencode` for
  OpenCode 1.x).

Harbor agents absent from `AGENTS` are rejected, and `REFUSED_AGENTS` gives
specific reasons for evaluated adapters that remain unsupported. To add an
agent, inspect its Harbor adapter (`harbor agent schema <name>`), pin its
version in `ImagePins`, add an `AgentProfile` here, and verify its hosts with
`tdb env check --canary --agent <name>` and a smoke run before setting
`verified=True`.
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
    """Raised when an agent, model, or credential cannot run closed book."""


@dataclass(frozen=True)
class Subscription:
    """Subscription (OAuth) login supported by an agent's Harbor adapter."""

    hosts: tuple[str, ...]
    env: Mapping[str, str]
    """Agent environment flags that instruct Harbor to use subscription login."""
    token_env: str | None = None
    """Host environment variable containing a login token."""
    file_env: str | None = None
    """Host environment variable specifying a credential file path."""
    default_file: str | None = None
    """Default credential file path when `file_env` is unset (`~` expands)."""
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
"""Canonical reasoning effort levels from lowest to highest. Each agent accepts
a subset (`Effort.levels`), and each model accepts a subset of that."""

DEFAULT_EFFORT = "default"
"""Value for `--effort` that keeps the harness default (sets no kwarg)."""


@dataclass(frozen=True)
class Effort:
    """Maps `--effort` to a Harbor reasoning effort kwarg."""

    kwarg: str
    """Harbor kwarg for the effort level (from `harbor agent schema <name>`)."""
    levels: tuple[str, ...]
    """Accepted levels from lowest to highest. Harbor validates enumerated
    kwargs; for free string kwargs, validation here catches invalid values
    before launch."""
    how: str
    """CLI flag or option Harbor generates from the kwarg."""
    note: str = ""
    """Default behavior and how the harness handles unsupported levels."""
    legacy_kwargs: tuple[str, ...] = ()
    """Kwargs used in earlier job outputs that `tdb report` still recognizes."""


@dataclass(frozen=True)
class AgentProfile:
    """Configuration for running one Harbor agent closed book."""

    name: str
    """Agent name in TrialDesignBench (`tdb run --agent`, manifests, reports)."""
    title: str
    providers: tuple[str, ...]
    version_pin: str
    """Field name on `ImagePins` storing the pinned CLI version."""
    preinstalled: bool
    """True when the image includes the CLI so Harbor skips installation."""
    effort: Effort
    """Mapping from `--effort` to Harbor kwargs."""
    harbor_class: str
    """Plugin class in `trialdesignbench.harbor_agents` loaded via Harbor's
    `import_path` to keep instructions off exec arguments and env vars."""
    harbor_name: str
    """Harbor adapter name recorded in `result.json` (`agent_info.name`);
    `tdb report` maps this back to `name`."""
    setup_hosts: tuple[str, ...] = ()
    """Extra hosts required by Harbor's install step during agent setup only."""
    kwargs: Mapping[str, Any] = field(default_factory=dict)
    """Closed book kwargs for Harbor's adapter (all set `disable_web_search`)."""
    env: Mapping[str, str] = field(default_factory=dict)
    """Closed book environment variables for the CLI (`agents[].env`)."""
    disabled_tools: tuple[str, ...] = ()
    """CLI web tool names disabled by this profile and flagged by the grader."""
    subscription: Subscription | None = None
    verified: bool = False
    """True when API and setup hosts passed the canary and a smoke run."""
    note: str = ""

    @property
    def version(self) -> str:
        return str(getattr(environment.PINS, self.version_pin))

    @property
    def image_label(self) -> str:
        """Docker image label recording the pinned version."""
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
            note="When unset, the CLI uses the model default (`high` for most "
            "models). Unsupported levels fall back to the highest supported "
            "level at or below the requested one; unknown values are dropped "
            "with a warning, so `tdb run` rejects them.",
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
            note="When unset, Codex defaults to `medium`. Sends the value as "
            "`reasoning.effort` (which defines these seven levels); an "
            "unsupported level fails the API request and the trial.",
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
            note="When unset, grok uses the model default (`high` on grok-4.x). "
            "Each model accepts only the levels in its menu (`grok-4.7`: "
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
            note="When unset, OpenCode sends no effort so the provider default "
            "applies. Levels map to model variants in the bundled catalog; "
            "unsupported levels fail at step 1 with `Variant unavailable`.",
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
        "search_web and read_url_content, and exposes no option to disable them"
    ),
    "antigravity-cli": (
        "Harbor's adapter overwrites Antigravity CLI settings on every run "
        "and exposes no option to disable web search"
    ),
    "kimi-code": (
        "Harbor records no ATIF trajectory, so the grader cannot verify "
        "closed book execution and every trial scores 0"
    ),
    "muse-code": (
        "Harbor records no ATIF trajectory (every trial scores 0), exposes no "
        "documented way to disable web tools, and cannot pin the CLI version"
    ),
}

_BY_NAME: Mapping[str, AgentProfile] = {a.name: a for a in AGENTS}
_BY_HARBOR_NAME: Mapping[str, AgentProfile] = {a.harbor_name: a for a in AGENTS}


def supported_names() -> tuple[str, ...]:
    """Returns the names of all supported agents."""
    return tuple(_BY_NAME)


def get_profile(name: str) -> AgentProfile:
    """Returns the `AgentProfile` for `name`, or raises `AgentError`."""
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
    """Maps a Harbor adapter name from `result.json` to its `tdb` agent name.

    Returns unrecognized names unchanged (for example, external agents or
    Harbor's earlier OpenCode 1.x adapter name `opencode`).
    """
    profile = _BY_HARBOR_NAME.get(harbor_name)
    return profile.name if profile is not None else harbor_name


def import_path(profile: AgentProfile) -> str:
    """Returns the Harbor `import_path` for `profile`.

    `tdb run` specifies `import_path` instead of Harbor's `name` because
    Harbor resolves a valid `name` first and skips the plugin.
    """
    return f"{HARBOR_PLUGIN_MODULE}:{profile.harbor_class}"


def model_provider(profile: AgentProfile, model: str) -> str:
    """Extracts and validates the provider prefix of `model` for `profile`."""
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
    """Returns the model API hosts allowed during `agent.run()`."""
    if auth == "api":
        return (PROVIDERS[provider].host,)
    if profile.subscription is None:
        raise AgentError(f"{profile.name} supports only --auth api")
    return profile.subscription.hosts


def hosts_verified(profile: AgentProfile, auth: AuthMode) -> tuple[bool, str]:
    """Checks whether the allowlist for `profile` and `auth` passed smoke tests."""
    if auth == "subscription" and profile.subscription is not None:
        return profile.subscription.verified, profile.subscription.note
    note = profile.note or (
        f"confirm with `tdb env check --canary --agent {profile.name}` and a smoke run"
    )
    return profile.verified, note


def effort_kwargs(profile: AgentProfile, level: str | None) -> dict[str, str]:
    """Returns Harbor kwargs for `level`, or an empty dict for the default.

    Validates `level` before launch because Claude Code drops unknown values
    with a warning instead of failing.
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
    """Extracts the reasoning effort level from recorded Harbor agent kwargs.

    Used by `tdb report` when reading each trial's `result.json`. Returns
    `None` for the harness default or an unknown agent.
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
    """Credential forwarding configuration for Harbor (variable names only)."""

    env: Mapping[str, str] = field(default_factory=dict)
    """Entries for `agents[].env` selecting subscription auth in Harbor."""
    key_name: str | None = None
    """Host variable for `agents[].model_api_key_name`, or `None` to use
    Harbor's default mapping for the provider."""


def resolve_auth(
    profile: AgentProfile,
    auth: AuthMode,
    provider: str,
    env: Mapping[str, str],
) -> AgentAuth:
    """Validates host credentials and returns how Harbor should forward them.

    Harbor adapters read API keys and tokens directly from the host
    environment; this function checks only presence and writes no secret values
    to `job.yaml`. For providers without a Harbor mapping
    (`Provider.harbor_credential` is False), sets `key_name` so Harbor passes
    only that variable.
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
