"""Model providers called by agents and rubric judges.

Each provider has a short lowercase name (with hyphens between words) that
forms the `<provider>/` prefix of every model string in TrialDesignBench:
`tdb run --model`, `tdb build --judge-model`, and `TDB_JUDGE_MODEL`. The name
determines both the API key variable and the exact API hostname, driving
credential validation and network allowlists from the model string alone.
`trialdesignbench.agents` lists the providers each agent supports, and
`trialdesignbench.judge` names each judge after its provider.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class Provider:
    """Configuration for a model API authenticated with an API key."""

    name: str
    """Provider identifier used as the `<provider>/` prefix in model strings."""
    title: str
    """Display name."""
    key_env: str
    """Host environment variable containing the API key."""
    host: str
    """Exact API hostname for egress allowlists (no wildcards)."""
    harbor_credential: bool = True
    """True when Harbor maps the provider to `key_env` automatically.

    False when Harbor lacks a mapping for the provider and would fall back to
    the adapter's default key from another provider. In that case, `tdb run`
    sets `agents[].model_api_key_name` to `key_env` so Harbor forwards only
    that host environment variable at launch without writing the secret to
    `job.yaml`.
    """


# Use exact hostnames without wildcards so egress rules remain portable.
PROVIDERS: Mapping[str, Provider] = {
    p.name: p
    for p in (
        Provider("anthropic", "Anthropic", "ANTHROPIC_API_KEY", "api.anthropic.com"),
        Provider("openai", "OpenAI", "OPENAI_API_KEY", "api.openai.com"),
        Provider("xai", "xAI", "XAI_API_KEY", "api.x.ai"),
        # OpenCode Go is a subscription gateway with its own model IDs.
        # Harbor maps only the `opencode` (Zen) provider to OPENCODE_API_KEY.
        Provider(
            "opencode-go",
            "OpenCode Go",
            "OPENCODE_API_KEY",
            "opencode.ai",
            harbor_credential=False,
        ),
    )
}


def split_model(model: str) -> tuple[str, str]:
    """Splits a `<provider>/<model>` string into `(provider, model_id)`.

    Splits on the first `/`, so model IDs can contain slashes. Raises
    `ValueError` if either part is empty. Callers validate the provider name
    against the set they accept.
    """
    prefix, sep, rest = model.partition("/")
    if not sep or not prefix or not rest:
        raise ValueError(f"model must be <provider>/<model>; got {model!r}")
    return prefix, rest
