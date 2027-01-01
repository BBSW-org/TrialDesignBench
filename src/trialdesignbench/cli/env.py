from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Annotated

import typer
from rich.markup import escape

from trialdesignbench import agents, environment
from trialdesignbench.agents import AgentError, AuthMode
from trialdesignbench.canary import write_canary_task
from trialdesignbench.cli._console import console, fail, warn

app = typer.Typer(
    help="Build and check the shared environment image.", no_args_is_help=True
)


@app.command("build")
def build(
    tag: Annotated[str | None, typer.Option("--tag", help="Image tag.")] = None,
    platform: Annotated[
        list[str] | None,
        typer.Option(
            "--platform",
            help="Target platform, such as linux/amd64 (repeat for multiarch buildx).",
        ),
    ] = None,
    push: Annotated[
        bool, typer.Option("--push", help="Push image (multiarch buildx only).")
    ] = False,
    tdb_source: Annotated[
        str, typer.Option("--tdb-source", help="auto, local (build wheel), or pypi.")
    ] = "auto",
    no_cache: Annotated[
        bool, typer.Option("--no-cache", help="Build without Docker layer cache.")
    ] = False,
    context: Annotated[
        Path | None,
        typer.Option(
            "--context", help="Keep the staged build context in this directory."
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Stage context and print build command only."),
    ] = False,
) -> None:
    """Build the shared agent and verifier image with pinned versions."""
    image = tag or environment.default_image()
    tmp = None
    if context is None:
        tmp = tempfile.TemporaryDirectory(prefix="tdb-env-")
        context = Path(tmp.name)
    try:
        info = environment.stage_context(context, tdb_source=tdb_source)
        cmd = environment.build_command(
            image, context, platforms=platform, push=push, no_cache=no_cache
        )
        console.print(f"staged context: {escape(json.dumps(info))}")
        console.print(f"command: {escape(shlex.join(cmd))}")
        if dry_run:
            return
        code = subprocess.run(cmd, check=False).returncode
        if code != 0:
            fail(f"docker build failed with code {code}", code)
    finally:
        if tmp is not None:
            tmp.cleanup()
    console.print(f"[green]built[/green] {escape(image)}")


@app.command("check")
def check(
    tag: Annotated[str | None, typer.Option("--tag", help="Image tag.")] = None,
    canary: Annotated[
        bool,
        typer.Option("--canary", help="Also run the network canary through Harbor."),
    ] = False,
    agent: Annotated[
        str, typer.Option("--agent", help="Agent whose hosts the canary allows.")
    ] = "claude-code",
    provider: Annotated[
        str | None,
        typer.Option(
            "--provider",
            help="Model provider for --auth api (default: the agent's first).",
        ),
    ] = None,
    auth: Annotated[str, typer.Option("--auth", help="api or subscription.")] = "api",
    jobs_dir: Annotated[
        Path, typer.Option("--jobs-dir", help="Directory for Harbor job outputs.")
    ] = Path("jobs"),
) -> None:
    """Check the image's R packages and tools, and optionally run the network canary.

    The canary runs with Harbor's `oracle` agent and tests both network phases:
    agent setup (model API and install hosts) and agent execution (model API
    hosts only).
    """
    image = tag or environment.default_image()
    host_warning = environment.docker_host_warning()
    if host_warning:
        warn(host_warning)
    code = subprocess.run(environment.check_command(image), check=False).returncode
    if code != 0:
        fail(f"environment check failed for {image} (exit {code})", code)
    console.print(f"[green]ok[/green] {escape(image)} tools and R packages")
    if not canary:
        return
    if auth not in ("api", "subscription"):
        fail("--auth must be api or subscription")
    mode: AuthMode = auth  # type: ignore[assignment]
    try:
        profile = agents.get_profile(agent)
        chosen = provider or profile.providers[0]
        agents.model_provider(profile, f"{chosen}/canary")
        hosts = agents.api_hosts(profile, mode, chosen)
    except AgentError as exc:
        fail(str(exc))
    if shutil.which("harbor") is None:
        fail("`harbor` not found; install `trialdesignbench[harbor]` (Python 3.12+)")
    with tempfile.TemporaryDirectory(prefix="tdb-canary-") as tmp:
        task = write_canary_task(
            Path(tmp),
            image=image,
            agent_hosts=hosts,
            setup_hosts=profile.setup_hosts,
            agent_probe=True,
        )
        job_name = f"canary-{agent}-{chosen}-{auth}"
        cmd = [
            "harbor",
            "run",
            "-p",
            str(task),
            "-a",
            "oracle",
            "-o",
            str(jobs_dir.resolve()),
            "--job-name",
            job_name,
            "--n-concurrent",
            "1",
            "--yes",
        ]
        console.print(f"command: {escape(shlex.join(cmd))}")
        subprocess.run(cmd, check=False)
        job_dir = jobs_dir.resolve() / job_name
        results = sorted(job_dir.glob("*/verifier/canary.json"))
        if not results:
            fail(f"canary produced no result in {job_dir}")
        data = json.loads(results[-1].read_text())
        console.print_json(data=data)
        if data.get("reasons"):
            fail("network canary FAILED: " + "; ".join(data["reasons"]))
    setup = ", ".join(profile.setup_hosts) or "none"
    console.print(
        f"[green]ok[/green] network canary for {agent} ({auth}): agent phase "
        f"{', '.join(hosts)}; setup adds {setup}"
    )
