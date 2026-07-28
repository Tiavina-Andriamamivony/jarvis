"""Command-line entry point.

This layer holds no business logic: it parses arguments, loads config, asks the
registry what is installed, and prints. Phase 1 ships the read-only commands
(`providers`, `config`, `doctor`); `start` arrives with the session manager.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Annotated

import typer

from jarvis import __version__
from jarvis.core.config import ConfigError, config_path, load_config
from jarvis.providers.registry import SPECS, Tier, detect

app = typer.Typer(
    name="jarvis",
    help="Voice layer for the AI coding agents already installed on your machine.",
    no_args_is_help=False,
    add_completion=True,
)

# Package managers are probed only to *suggest* a provider that is installed but
# missing from PATH. PATH itself remains the source of truth (see registry).
_HINT_MANAGERS = ("npm", "pipx", "pip", "cargo", "brew", "pacman", "yay", "paru")


def _load(config_file: Path | None) -> object:
    try:
        return load_config(config_file)
    except ConfigError as exc:
        typer.secho(f"config error: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=2) from exc


@app.command("providers")
def providers_cmd(
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
    verbose: Annotated[bool, typer.Option("--verbose", "-v", help="Show notes.")] = False,
) -> None:
    """List detected providers with their tier and measured capabilities."""
    cfg = _load(config_file)
    commands = {pid: pc.command for pid, pc in cfg.providers.items()}  # type: ignore[attr-defined]
    found = detect(commands=commands)

    if not found:
        typer.secho("No providers detected.", fg=typer.colors.YELLOW)
        typer.echo("\nJarvis drives agents you already have. Looked for:")
        for spec in SPECS:
            typer.echo(f"  {'/'.join(spec.executables)}")
        typer.echo("\nInstall one, or set providers.<id>.command in " + str(config_path()))
        raise typer.Exit(code=1)

    typer.secho(f"Providers detected ({len(found)})\n", bold=True)
    for index, item in enumerate(found, start=1):
        tier_colour = {
            Tier.ACP: typer.colors.GREEN,
            Tier.JSONL: typer.colors.CYAN,
            Tier.PTY: typer.colors.YELLOW,
        }[item.spec.tier]
        typer.echo(f"  [{index}] ", nl=False)
        typer.secho(f"{item.name:<14}", bold=True, nl=False)
        tier_text = f"tier {item.spec.tier.value} {item.spec.tier.label:<16}"
        typer.secho(tier_text, fg=tier_colour, nl=False)
        typer.echo(item.spec.capabilities.summary())
        typer.secho(f"      {item.path}", fg=typer.colors.BRIGHT_BLACK)
        if item.spec.warning:
            typer.secho(f"      ! {item.spec.warning}", fg=typer.colors.YELLOW)
        if verbose and item.spec.notes:
            typer.secho(f"      {item.spec.notes}", fg=typer.colors.BRIGHT_BLACK)

    missing = [s for s in SPECS if s.id not in {f.id for f in found}]
    if missing and verbose:
        typer.echo("\nNot found: " + ", ".join(s.name for s in missing))


@app.command("config")
def config_cmd(
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
    show_path: Annotated[bool, typer.Option("--path", help="Print the path only.")] = False,
) -> None:
    """Show the effective configuration after all precedence layers."""
    target = config_file or config_path()
    if show_path:
        typer.echo(str(target))
        return

    cfg = _load(config_file)
    state = "found" if target.is_file() else "not found (using defaults)"
    typer.secho(f"{target}  ", nl=False, bold=True)
    typer.secho(f"[{state}]", fg=typer.colors.BRIGHT_BLACK)
    typer.echo()
    typer.echo(cfg.model_dump_json(indent=2))  # type: ignore[attr-defined]


@app.command("doctor")
def doctor_cmd(
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
) -> None:
    """Check providers, audio and credentials. Exits non-zero if voice is unusable."""
    cfg = _load(config_file)
    problems = 0

    def check(label: str, ok: bool, detail: str = "", *, fatal: bool = False) -> None:
        nonlocal problems
        mark, colour = ("ok", typer.colors.GREEN) if ok else ("--", typer.colors.YELLOW)
        if not ok and fatal:
            mark, colour = "!!", typer.colors.RED
            problems += 1
        typer.secho(f"  [{mark}] ", fg=colour, nl=False)
        typer.echo(f"{label:<22}{detail}")

    typer.secho("Providers", bold=True)
    found = detect(commands={p: c.command for p, c in cfg.providers.items()})  # type: ignore[attr-defined]
    check(
        "detected",
        bool(found),
        ", ".join(f"{f.name} (tier {f.spec.tier.value})" for f in found) or "none",
        fatal=True,
    )

    typer.secho("\nAudio", bold=True)
    check("libportaudio", _has_portaudio(), "required for mic capture and playback")
    try:
        import sounddevice  # type: ignore[import-not-found]  # noqa: F401

        check("sounddevice", True, "installed")
    except Exception as exc:  # pragma: no cover - depends on the environment
        check("sounddevice", False, f"missing ({type(exc).__name__}); install jarvis[voice]")

    typer.secho("\nCredentials", bold=True)
    has_key = bool(os.environ.get("ELEVENLABS_API_KEY"))
    check(
        "ELEVENLABS_API_KEY",
        has_key,
        "set" if has_key else "unset -- voice disabled, text still works",
    )

    typer.secho("\nEnvironment", bold=True)
    check("python", sys.version_info >= (3, 11), sys.version.split()[0], fatal=True)
    hints = [m for m in _HINT_MANAGERS if shutil.which(m)]
    check("package managers", bool(hints), ", ".join(hints) or "none found")

    typer.echo()
    if problems:
        typer.secho(f"{problems} blocking problem(s).", fg=typer.colors.RED)
        raise typer.Exit(code=1)
    typer.secho("Ready.", fg=typer.colors.GREEN)


def _has_portaudio() -> bool:
    """True if PortAudio is loadable. Cheap probe, no audio device opened."""
    import ctypes.util

    if ctypes.util.find_library("portaudio") is not None:
        return True
    fallbacks = ("/usr/lib/libportaudio.so.2", "/usr/local/lib/libportaudio.so.2")
    return any(Path(p).exists() for p in fallbacks)


@app.callback(invoke_without_command=True)
def root(
    ctx: typer.Context,
    version: Annotated[bool, typer.Option("--version", "-V", help="Show version.")] = False,
) -> None:
    """Run with no arguments to start a session (arrives in phase 4)."""
    if version:
        typer.echo(f"jarvis {__version__}")
        raise typer.Exit()
    if ctx.invoked_subcommand is not None:
        return
    typer.secho("jarvis " + __version__, bold=True)
    typer.echo("\nInteractive session lands in phase 4. Available now:\n")
    typer.echo("  jarvis providers    list detected agents and capabilities")
    typer.echo("  jarvis doctor       check audio, credentials and binaries")
    typer.echo("  jarvis config       show effective configuration")


def main() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
