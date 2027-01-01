"""Harbor agent classes `tdb run` launches: Harbor's adapters, with the
rendered instruction kept off exec argv and env.

This module is a Harbor plugin, not a core module. Harbor imports it through
the `import_path` of each agent in the `job.yaml` that `tdb run` writes:
`tdb run` copies this file beside the task copies as `tdb_harbor_agents.py`
and puts that directory on `PYTHONPATH` for the `harbor` process. It imports
Harbor and the standard library only, never the rest of this package, and no
`tdb` command imports it, so the core modules still never import Harbor.

## Why

An adapter that hands the rendered instruction to its CLI as an argument or
an environment variable does so inside one `docker compose exec` call. Both
cross an `execve` boundary on the host, and again inside the container, where
Linux caps a single argument or environment string at `MAX_ARG_STRLEN`
(128 KiB; 32 KiB on Windows). An instruction with a protocol or SAP of a few
hundred kilobytes then kills the trial before the agent starts: `OSError:
[Errno 7] Argument list too long: 'docker'`.

Harbor's adapters for Claude Code, Codex CLI, and OpenCode upload the
instruction to a file and redirect the CLI's stdin from it
(harbor-framework/harbor#3019). Its Grok Build adapter still passes the
instruction as a quoted argument, `grok --single '<instruction>'`, in Harbor
0.31.0 and 0.32.0.

## What the classes do

Each class below subclasses Harbor's adapter for one agent and changes only
how the instruction travels. `run()` records the rendered instruction, and
`_exec()`, the choke point for every command an installed agent runs, looks
for it in each command and its environment:

- A command that does not carry the instruction passes through untouched.
  That is every command of the adapters with a file transport, for which the
  class is a guard and nothing else.
- A command that carries it as a quoted argument is rewritten by the class's
  `_tdb_rewrite_argv` rule. The instruction is written to a temporary file,
  uploaded with `environment.upload_file()` to `REMOTE_INSTRUCTION_PATH`
  (`docker compose cp`, which has no such limit), and read by the CLI from
  there: `grok --prompt-file FILE`.
- Anything else fails the trial with `InstructionTransportError` instead of
  launching: an argument the class has no rule for, an argument still
  present after the rewrite, or an environment variable holding the
  instruction.

What the CLI receives is byte-identical to the instruction Harbor rendered.
Every other upstream behavior (credentials, settings files, skills, sessions,
cleanup, trajectories, `name()`, `version()`) is inherited unchanged, so the
trial's `result.json` records the agent under the name of Harbor's adapter:
`claude-code`, `codex`, `grok-build`, or `opencode-v2`.
"""

from __future__ import annotations

import shlex
import tempfile
from collections.abc import Mapping
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path, PurePosixPath
from typing import Any

from harbor.agents.installed.claude_code import ClaudeCode as _ClaudeCode
from harbor.agents.installed.codex import Codex as _Codex
from harbor.agents.installed.grok_build import GrokBuild as _GrokBuild
from harbor.agents.installed.opencode_v2 import OpenCodeV2 as _OpenCodeV2

REMOTE_INSTRUCTION_PATH = PurePosixPath("/installed-agent/tdb-instruction.md")
"""Where a rewrite rule uploads the rendered instruction in the agent container.

`/installed-agent` is created by Harbor's `BaseInstalledAgent.setup()` (root,
mode 755) before any agent runs; the file is uploaded with mode 644 so the
agent user can read it.
"""


class InstructionTransportError(RuntimeError):
    """A launch command or its environment carries the instruction in a shape
    this module cannot relocate. Raised instead of launching that way."""


def _harbor_version() -> str:
    try:
        return version("harbor")
    except PackageNotFoundError:
        return "unknown"


def _count_tokens(command: str, token: str) -> int:
    """Occurrences of `token` in `command` delimited by whitespace or an end."""
    count = 0
    start = 0
    while (index := command.find(token, start)) != -1:
        end = index + len(token)
        before = command[index - 1] if index else " "
        after = command[end] if end < len(command) else " "
        if before.isspace() and after.isspace():
            count += 1
        start = end
    return count


def _replace_once(command: str, old: str, new: str, agent: str) -> str:
    """Replace the single occurrence of `old`; anything else is a shape this
    module does not know."""
    if command.count(old) != 1:
        raise InstructionTransportError(
            f"{agent}: Harbor {_harbor_version()} launches the agent with a "
            f"command this version of trialdesignbench does not know (expected "
            f"exactly one {old[:60]!r}); refusing to pass the instruction on the "
            "command line"
        )
    return command.replace(old, new)


class FileInstructionMixin:
    """Keep the rendered instruction off exec argv and env.

    Mix in before a `harbor.agents.installed.base.BaseInstalledAgent` subclass.
    Adapters that pass the instruction as a command argument override
    `_tdb_rewrite_argv` with the CLI's file or stdin option; adapters that
    already deliver it through a file need nothing more.
    """

    _tdb_instruction: str | None = None
    _tdb_uploaded: bool = False

    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        # Upstream's run() is wrapped by `with_prompt_template`, which renders
        # the prompt template; render here too so the exact string Harbor
        # would put into a command or env var is known. Pass the raw
        # instruction on so it is rendered once.
        self._tdb_instruction = self.render_instruction(instruction)  # type: ignore[attr-defined]
        self._tdb_uploaded = False
        try:
            await super().run(instruction, environment, context)  # type: ignore[misc]
        finally:
            self._tdb_instruction = None
            self._tdb_uploaded = False

    async def _exec(
        self,
        environment: Any,
        command: str,
        user: str | int | None = None,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        timeout_sec: int | None = None,
        **kwargs: Any,
    ) -> Any:
        if self._tdb_instruction is not None:
            command = await self._tdb_relocate(environment, command, env)
        return await super()._exec(  # type: ignore[misc]
            environment,
            command,
            user=user,
            env=env,
            cwd=cwd,
            timeout_sec=timeout_sec,
            **kwargs,
        )

    async def _tdb_relocate(
        self, environment: Any, command: str, env: Mapping[str, str] | None
    ) -> str:
        """Return `command` without the instruction, uploading it if needed.

        The instruction is recognized as its `shlex.quote` form standing alone
        as a word of the command, or as the exact value of an environment
        variable. A command with neither passes through unchanged.
        """
        instruction = self._tdb_instruction
        assert instruction is not None
        carriers = sorted(k for k, v in (env or {}).items() if v == instruction)
        if carriers:
            raise InstructionTransportError(
                f"{self._tdb_agent_name()}: Harbor {_harbor_version()} passes the "
                f"instruction in the environment variable {carriers[0]}, which "
                "this version of trialdesignbench has no rule for"
            )
        quoted = shlex.quote(instruction)
        if _count_tokens(command, quoted) == 0:
            return command
        path = REMOTE_INSTRUCTION_PATH.as_posix()
        command = self._tdb_rewrite_argv(command, quoted, path)
        if quoted in command or instruction in command:
            raise InstructionTransportError(
                f"{self._tdb_agent_name()}: the instruction is still on the "
                "command line after rewriting the launch command"
            )
        await self._tdb_upload(environment)
        return command

    def _tdb_rewrite_argv(self, command: str, quoted: str, path: str) -> str:
        raise InstructionTransportError(
            f"{self._tdb_agent_name()}: Harbor {_harbor_version()} passes the "
            "instruction as a command argument, which this version of "
            "trialdesignbench has no rule for"
        )

    async def _tdb_upload(self, environment: Any) -> None:
        if self._tdb_uploaded:
            return
        assert self._tdb_instruction is not None
        with tempfile.TemporaryDirectory(prefix="tdb-instruction-") as tmp:
            local = Path(tmp) / REMOTE_INSTRUCTION_PATH.name
            # Bytes, not text: no newline translation on any host.
            local.write_bytes(self._tdb_instruction.encode("utf-8"))
            # `docker compose cp` keeps the mode; the agent user must read it.
            local.chmod(0o644)
            await environment.upload_file(local, REMOTE_INSTRUCTION_PATH.as_posix())
        self._tdb_uploaded = True

    def _tdb_agent_name(self) -> str:
        try:
            return str(self.name())  # type: ignore[attr-defined]
        except Exception:
            return type(self).__name__


class ClaudeCode(FileInstructionMixin, _ClaudeCode):
    """Claude Code. Harbor uploads the instruction and runs `claude --print`
    with its stdin redirected from the file; nothing to rewrite."""


class Codex(FileInstructionMixin, _Codex):
    """Codex CLI. Harbor uploads the instruction and runs `codex exec -- -`
    with its stdin redirected from the file; nothing to rewrite."""


class GrokBuild(FileInstructionMixin, _GrokBuild):
    """Grok Build. `grok --single '<instruction>'` becomes
    `grok --prompt-file FILE`, its single-turn prompt from a file."""

    def _tdb_rewrite_argv(self, command: str, quoted: str, path: str) -> str:
        return _replace_once(
            command,
            f"--single {quoted}",
            f"--prompt-file {shlex.quote(path)}",
            self._tdb_agent_name(),
        )


class OpenCode(FileInstructionMixin, _OpenCodeV2):
    """OpenCode 2.x, through Harbor's `opencode-v2` adapter. Harbor uploads
    the instruction and runs `opencode run` with its stdin redirected from the
    file; nothing to rewrite."""


__all__ = [
    "REMOTE_INSTRUCTION_PATH",
    "ClaudeCode",
    "Codex",
    "FileInstructionMixin",
    "GrokBuild",
    "InstructionTransportError",
    "OpenCode",
]
