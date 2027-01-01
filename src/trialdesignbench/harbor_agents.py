"""Harbor agent plugin classes that keep rendered instructions off exec argv and env.

Harbor imports this plugin inside its own process through each agent's
`import_path` in `job.yaml`. `tdb run` copies this file beside the task copies
as `tdb_harbor_agents.py` and puts that directory on `PYTHONPATH`. This module
imports Harbor and the Python standard library only, and no `tdb` command
imports it, keeping core modules independent of Harbor.

## Background

Passing a rendered instruction as a CLI argument or environment variable sends
it through a single `docker compose exec` call. Linux limits a single argument
or environment string to `MAX_ARG_STRLEN` (128 KiB; 32 KiB on Windows) on both
the host and inside the container, so a full protocol or SAP of several hundred
kilobytes aborts the trial before launch (`OSError: [Errno 7] Argument list too
long: 'docker'`).

Harbor's Claude Code, Codex CLI, and OpenCode adapters upload the instruction
to a file and redirect stdin from it (harbor-framework/harbor#3019). Its Grok
Build adapter passes a quoted argument (`grok --single '<instruction>'`) in
Harbor 0.31.0 and 0.32.0.

## Plugin behavior

Each class subclasses Harbor's adapter for one agent and changes only
instruction transport. `run()` records the rendered instruction, and `_exec()`
inspects every command and its environment before execution:

- Commands that omit the instruction pass through unchanged. For adapters that
  already use file transport, the subclass acts solely as a guard.
- Commands that include the instruction as a quoted argument are rewritten by
  `_tdb_rewrite_argv`. The plugin writes the instruction to a temporary file,
  uploads it via `environment.upload_file()` to `REMOTE_INSTRUCTION_PATH`
  (`docker compose cp` has no argv size limit), and updates the command to read
  from that file (`grok --prompt-file FILE`).
- Any unrecognized transport (an unhandled argument, an instruction still
  present after rewriting, or an environment variable carrying the instruction)
  raises `InstructionTransportError` before launching the command.

The uploaded file preserves the exact UTF-8 bytes of Harbor's rendered
instruction. Credentials, settings, skills, sessions, cleanup, trajectories,
`name()`, and `version()` are inherited unchanged, so `result.json` records
Harbor's adapter name (`claude-code`, `codex`, `grok-build`, or `opencode-v2`).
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
"""Destination path inside the agent container for uploaded instructions.

Harbor's `BaseInstalledAgent.setup()` creates `/installed-agent` (root, mode
755) before any agent runs. Files upload with mode 644 so the `agent` user can
read them.
"""


class InstructionTransportError(RuntimeError):
    """Raised when a command or environment carries an instruction that cannot
    be relocated to a file."""


def _harbor_version() -> str:
    try:
        return version("harbor")
    except PackageNotFoundError:
        return "unknown"


def _count_tokens(command: str, token: str) -> int:
    """Counts whitespace-delimited occurrences of `token` in `command`."""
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
    """Replaces the single occurrence of `old` with `new`, or raises
    `InstructionTransportError`."""
    if command.count(old) != 1:
        raise InstructionTransportError(
            f"{agent}: Harbor {_harbor_version()} launches the agent with an "
            f"unrecognized command format (expected exactly one {old[:60]!r}); "
            "aborting instead of passing the instruction on the command line"
        )
    return command.replace(old, new)


class FileInstructionMixin:
    """Mixin that keeps rendered instructions off exec arguments and env vars.

    Place before a `harbor.agents.installed.base.BaseInstalledAgent` subclass.
    Subclasses for adapters that pass instructions on the command line override
    `_tdb_rewrite_argv` to use a file or stdin flag; adapters that already use
    file transport need no override.
    """

    _tdb_instruction: str | None = None
    _tdb_uploaded: bool = False

    async def run(self, instruction: str, environment: Any, context: Any) -> None:
        # Upstream run() is wrapped by `with_prompt_template`; render here to
        # capture the exact string Harbor builds, then forward the raw
        # instruction so upstream renders it only once.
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
        """Returns `command` with the instruction moved to a file if present.

        Matches the instruction as a standalone `shlex.quote` token in
        `command` or as an exact environment variable value. Commands without
        either pass through unchanged.
        """
        instruction = self._tdb_instruction
        assert instruction is not None
        carriers = sorted(k for k, v in (env or {}).items() if v == instruction)
        if carriers:
            raise InstructionTransportError(
                f"{self._tdb_agent_name()}: Harbor {_harbor_version()} passes the "
                f"instruction in environment variable {carriers[0]}, which this "
                "version of trialdesignbench cannot rewrite"
            )
        quoted = shlex.quote(instruction)
        if _count_tokens(command, quoted) == 0:
            return command
        path = REMOTE_INSTRUCTION_PATH.as_posix()
        command = self._tdb_rewrite_argv(command, quoted, path)
        if quoted in command or instruction in command:
            raise InstructionTransportError(
                f"{self._tdb_agent_name()}: instruction remains on the command "
                "line after rewriting the launch command"
            )
        await self._tdb_upload(environment)
        return command

    def _tdb_rewrite_argv(self, command: str, quoted: str, path: str) -> str:
        raise InstructionTransportError(
            f"{self._tdb_agent_name()}: Harbor {_harbor_version()} passes the "
            "instruction as a command argument, which this version of "
            "trialdesignbench cannot rewrite"
        )

    async def _tdb_upload(self, environment: Any) -> None:
        if self._tdb_uploaded:
            return
        assert self._tdb_instruction is not None
        with tempfile.TemporaryDirectory(prefix="tdb-instruction-") as tmp:
            local = Path(tmp) / REMOTE_INSTRUCTION_PATH.name
            # Write raw UTF-8 bytes to prevent newline translation on any OS.
            local.write_bytes(self._tdb_instruction.encode("utf-8"))
            # `docker compose cp` preserves file permissions; allow agent reads.
            local.chmod(0o644)
            await environment.upload_file(local, REMOTE_INSTRUCTION_PATH.as_posix())
        self._tdb_uploaded = True

    def _tdb_agent_name(self) -> str:
        try:
            return str(self.name())  # type: ignore[attr-defined]
        except Exception:
            return type(self).__name__


class ClaudeCode(FileInstructionMixin, _ClaudeCode):
    """Claude Code adapter guard (Harbor already passes instructions via stdin)."""


class Codex(FileInstructionMixin, _Codex):
    """Codex CLI adapter guard (Harbor already passes instructions via stdin)."""


class GrokBuild(FileInstructionMixin, _GrokBuild):
    """Grok Build adapter that rewrites `grok --single '<instruction>'` to
    `grok --prompt-file FILE`."""

    def _tdb_rewrite_argv(self, command: str, quoted: str, path: str) -> str:
        return _replace_once(
            command,
            f"--single {quoted}",
            f"--prompt-file {shlex.quote(path)}",
            self._tdb_agent_name(),
        )


class OpenCode(FileInstructionMixin, _OpenCodeV2):
    """OpenCode 2 adapter guard wrapping Harbor's `opencode-v2` adapter
    (Harbor already passes instructions via stdin)."""


__all__ = [
    "REMOTE_INSTRUCTION_PATH",
    "ClaudeCode",
    "Codex",
    "FileInstructionMixin",
    "GrokBuild",
    "InstructionTransportError",
    "OpenCode",
]
