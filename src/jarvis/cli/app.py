"""Command-line entry point.

This layer holds no business logic: it parses arguments, loads config, asks the
registry what is installed, and prints. ``send`` is the exception only in that it
drives one turn, and even there the printing is all it owns -- the adapter does
the rest.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import shutil
import sys
from pathlib import Path
from typing import Annotated, Any

import typer

from jarvis import __version__
from jarvis.cli import select
from jarvis.core.config import ConfigError, config_path, load_config
from jarvis.core.events import (
    CommandSent,
    PermissionRequest,
    ProviderError,
    ProviderOutput,
    ProviderState,
    ToolCall,
)
from jarvis.providers.base import ProviderFailure, State
from jarvis.providers.registry import SPECS, DetectedProvider, Tier, detect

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


@app.command("start")
def start_cmd(
    provider: Annotated[
        str | None,
        typer.Option("--provider", "-p", help="Skip the menu and use this provider id."),
    ] = None,
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
    no_voice: Annotated[
        bool, typer.Option("--no-voice", help="Text only: skip the microphone entirely.")
    ] = False,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show what would be launched, then stop.")
    ] = False,
) -> None:
    """Pick a provider for the current directory and open the HUD."""
    cfg = _load(config_file)
    commands = {pid: pc.command for pid, pc in cfg.providers.items()}  # type: ignore[attr-defined]
    found = detect(commands=commands)

    if not found:
        typer.secho("No providers detected.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    try:
        choice = select.prompt(found, requested=provider or cfg.provider)  # type: ignore[attr-defined]
    except select.SelectionError as exc:
        typer.secho(f"{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    spec = choice.provider.spec
    if dry_run:
        typer.secho(f"\n{spec.name}", bold=True, nl=False)
        typer.secho(
            f"  tier {spec.tier.value} ({spec.tier.label})", fg=typer.colors.BRIGHT_BLACK
        )
        typer.echo(f"  {choice.provider.path}")
        typer.echo(f"  cwd: {Path.cwd()}")
        typer.echo(f"  would run: {' '.join([choice.provider.path.name, *spec.args])}")
        typer.echo(f"  capabilities: {spec.capabilities.summary()}")
        return

    try:
        from jarvis.ui.tui import run
    except ImportError as exc:
        typer.secho(f"the HUD needs Textual: install jarvis[ui] ({exc})", fg=typer.colors.RED)
        raise typer.Exit(code=1) from exc

    run(choice.provider, cfg, voice=not no_voice)  # type: ignore[arg-type]


@app.command("send")
def send_cmd(
    prompt: Annotated[str, typer.Argument(help="Prompt to send to the provider.")],
    provider: Annotated[
        str | None,
        typer.Option("--provider", "-p", help="Provider id; defaults to config."),
    ] = None,
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
    thoughts: Annotated[
        bool, typer.Option("--thoughts", help="Also print the agent's reasoning.")
    ] = False,
) -> None:
    """Send one prompt and stream the answer as plain text.

    The phase 2 demonstration: no voice, no TUI, so a provider adapter can be
    judged on its own. Exits non-zero if the provider reports an error.
    """
    cfg = _load(config_file)
    commands = {pid: pc.command for pid, pc in cfg.providers.items()}  # type: ignore[attr-defined]
    found = detect(commands=commands)
    if not found:
        typer.secho("No providers detected.", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1)

    try:
        choice = select.resolve(found, requested=provider or cfg.provider)  # type: ignore[attr-defined]
    except select.SelectionError as exc:
        typer.secho(f"{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    failed = asyncio.run(_send(choice.provider, prompt, thoughts=thoughts))
    if failed:
        raise typer.Exit(code=1)


async def _send(detected: DetectedProvider, prompt: str, *, thoughts: bool) -> bool:
    """Run one turn against ``detected``. Returns True if an error was reported.

    The turn ends when the provider goes back to READY, not when its process
    exits: a tier A or Claude Code session stays alive for the next prompt, so
    waiting for exit would hang forever.
    """
    from jarvis.providers import factory

    prov = factory.build(detected, cwd=Path.cwd())
    failed = False

    try:
        await prov.start()
    except ProviderFailure as exc:
        typer.secho(f"{detected.name}: {exc}", fg=typer.colors.RED, err=True)
        return True

    async def read() -> None:
        nonlocal failed
        # start() already queued a READY of its own, so the turn only counts as
        # begun once its CommandSent shows up; otherwise we would stop reading
        # before the agent has said anything.
        started = False
        async for event in prov.stream():
            if isinstance(event, CommandSent):
                started = True
            elif isinstance(event, ProviderOutput):
                if event.channel == "assistant":
                    typer.echo(event.text, nl=False)
                elif event.channel == "thought" and thoughts:
                    typer.secho(event.text, fg=typer.colors.BRIGHT_BLACK, nl=False)
            elif isinstance(event, ToolCall):
                typer.secho(f"\n· {event.tool} ({event.status})", fg=typer.colors.CYAN)
            elif isinstance(event, PermissionRequest):
                # ADR-0007: never auto-approve. The adapter declines; say so.
                typer.secho(f"\n! declined: {event.description}", fg=typer.colors.YELLOW)
            elif isinstance(event, ProviderError):
                failed = True
                typer.secho(f"\n{event.message}", fg=typer.colors.RED, err=True)
            elif isinstance(event, ProviderState) and started and event.state == State.READY:
                return  # turn over

    reader = asyncio.create_task(read())
    try:
        await prov.send_prompt(prompt)
        await reader
    except ProviderFailure as exc:
        typer.secho(f"\n{exc}", fg=typer.colors.RED, err=True)
        failed = True
    except KeyboardInterrupt:
        await prov.cancel()
        failed = True
    finally:
        reader.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reader
        await prov.stop()

    typer.echo()
    return failed


@app.command("listen")
def listen_cmd(
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
    seconds: Annotated[
        float, typer.Option("--seconds", "-s", help="Stop after N seconds. 0 = until Ctrl+C.")
    ] = 0,
) -> None:
    """Show the vu-meter and live transcripts. The phase 3 demonstration.

    No provider is involved: this proves the microphone, the VAD gate and the
    transcription stream on their own, with a headset.
    """
    cfg = _load(config_file)
    asyncio.run(_listen(cfg, seconds))


async def _listen(cfg: object, seconds: float) -> None:
    from jarvis.core.events import AudioLevel, Event, EventBus, VoiceStart, VoiceText
    from jarvis.voice.session import AudioUnavailable, SttError, VoiceSession

    bus = EventBus()

    async def show(event: Event) -> None:
        if isinstance(event, AudioLevel):
            # Redrawn in place: a scrolling vu-meter is unreadable.
            filled = min(24, int(event.rms * 120))
            bar = "█" * filled + "·" * (24 - filled)
            typer.echo(f"\r  {bar} ", nl=False)
        elif isinstance(event, VoiceStart):
            typer.secho("\r  listening…" + " " * 20, fg=typer.colors.CYAN, nl=False)
        elif isinstance(event, VoiceText):
            if event.is_final:
                typer.secho(f"\r  » {event.text}" + " " * 20, fg=typer.colors.GREEN)
            else:
                typer.secho(
                    f"\r  · {event.text}" + " " * 20, fg=typer.colors.BRIGHT_BLACK, nl=False
                )

    bus.subscribe(handler=show, name="listen")
    await bus.start()

    voice = VoiceSession(cfg, bus)  # type: ignore[arg-type]
    try:
        await voice.start()
    except (AudioUnavailable, SttError) as exc:
        typer.secho(f"{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc

    typer.secho("Speak. Silence sends. Ctrl+C to stop.\n", fg=typer.colors.BRIGHT_BLACK)
    try:
        if seconds > 0:
            await asyncio.sleep(seconds)
        else:
            await asyncio.Event().wait()
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    finally:
        await voice.stop()
        await bus.aclose(drain=False)
        typer.echo()


@app.command("voices")
def voices_cmd(
    choose: Annotated[
        str | None,
        typer.Option("--set", help="Pick a voice by number, name or id, and save it."),
    ] = None,
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
) -> None:
    """List the voices available to your key, and pick one.

    With no options this prints the catalogue and asks. ``--set`` skips the
    question, which is what a script wants.
    """
    from jarvis.core.config import set_value
    from jarvis.voice import voices as catalogue
    from jarvis.voice.stt import api_key

    cfg = _load(config_file)
    current = cfg.tts.voice  # type: ignore[attr-defined]
    available, note = catalogue.catalogue(api_key())
    _print_voices(available, current, note)

    answer = choose
    if answer is None:
        typer.echo()
        answer = typer.prompt(
            "Voice (number, name or id; empty to keep)", default="", show_default=False
        )
    if not answer.strip():
        typer.secho(f"\nUnchanged: {current}", fg=typer.colors.BRIGHT_BLACK)
        return

    voice_id = catalogue.resolve(answer, available)
    written = set_value("tts", "voice", voice_id, config_file)
    name = next((v.name for v in available if v.voice_id == voice_id), voice_id)
    typer.secho(f"\n{name}", bold=True, nl=False)
    typer.secho(f"  {voice_id}", fg=typer.colors.BRIGHT_BLACK)
    typer.echo(f"saved to {written}")


def _print_voices(available: list[Any], current: str, note: str | None) -> None:
    """Render the catalogue, marking the one in use and the free-plan ones."""
    typer.secho(f"Voices ({len(available)})\n", bold=True)
    for index, voice in enumerate(available, start=1):
        mark = "*" if voice.voice_id == current else " "
        typer.secho(
            f" {mark}[{index}] ", fg=typer.colors.GREEN if mark == "*" else None, nl=False
        )
        typer.secho(f"{voice.name:<16}", bold=True, nl=False)
        typer.secho(f"{voice.voice_id:<24}", fg=typer.colors.BRIGHT_BLACK, nl=False)
        typer.echo(f"{voice.labels:<28}", nl=False)
        # Measured on a free key: the rest answer with a subscription error.
        typer.secho("free" if voice.free else "", fg=typer.colors.GREEN)
    if note:
        typer.secho(f"\n{note}", fg=typer.colors.YELLOW)
        typer.secho(
            "'free' marks voices a free plan can use; the others need a subscription.",
            fg=typer.colors.BRIGHT_BLACK,
        )


@app.command("setup")
def setup_cmd(
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
) -> None:
    """Walk through the three answers Jarvis needs: key, voice, provider.

    Every step is skippable with an empty answer, and each one is written as it is
    answered -- a Ctrl+C halfway through keeps what came before it.
    """
    from jarvis.core.config import set_value
    from jarvis.core.credentials import credentials_path, masked, write_key
    from jarvis.voice import voices as catalogue
    from jarvis.voice.stt import API_KEY_ENV, api_key

    cfg = _load(config_file)
    typer.secho("Jarvis setup\n", bold=True)

    # -- 1. the key ---------------------------------------------------------- #
    typer.secho("1. ElevenLabs API key", bold=True)
    key = api_key()
    if key:
        typer.echo(f"   current: {masked(key)}")
    else:
        typer.secho("   none: voice is off, text still works", fg=typer.colors.YELLOW)
    typer.secho("   https://elevenlabs.io/app/settings/api-keys", fg=typer.colors.BRIGHT_BLACK)
    # hide_input: a key pasted into a terminal stays in the scrollback otherwise.
    answer = typer.prompt(
        "   Key (empty to keep)", default="", show_default=False, hide_input=True
    )
    if answer.strip():
        key = answer.strip()
        written = write_key(API_KEY_ENV, key)
        typer.secho(f"   saved to {written} (0600)", fg=typer.colors.GREEN)
        if os.environ.get(API_KEY_ENV) and os.environ[API_KEY_ENV] != key:
            # The environment wins on the next run, so a stale export would make
            # this whole step look like it did nothing.
            typer.secho(
                f"   ! {API_KEY_ENV} is exported in this shell and overrides the file",
                fg=typer.colors.YELLOW,
            )

    # -- 2. the voice -------------------------------------------------------- #
    typer.secho("\n2. Voice", bold=True)
    current_voice = cfg.tts.voice  # type: ignore[attr-defined]
    available, note = catalogue.catalogue(key)
    _print_voices(available, current_voice, note)
    answer = typer.prompt(
        "   Voice (number, name or id; empty to keep)", default="", show_default=False
    )
    if answer.strip():
        voice_id = catalogue.resolve(answer, available)
        set_value("tts", "voice", voice_id, config_file)
        name = next((v.name for v in available if v.voice_id == voice_id), voice_id)
        typer.secho(f"   {name}  {voice_id}", fg=typer.colors.GREEN)

    # -- 3. the provider ----------------------------------------------------- #
    typer.secho("\n3. Default provider", bold=True)
    commands = {pid: pc.command for pid, pc in cfg.providers.items()}  # type: ignore[attr-defined]
    found = detect(commands=commands)
    if not found:
        typer.secho("   none detected; install an agent, then rerun", fg=typer.colors.YELLOW)
    else:
        for index, item in enumerate(found, start=1):
            mark = "*" if item.id == cfg.provider else " "  # type: ignore[attr-defined]
            typer.secho(
                f" {mark}[{index}] ", fg=typer.colors.GREEN if mark == "*" else None, nl=False
            )
            typer.secho(f"{item.name:<16}", bold=True, nl=False)
            typer.secho(
                f"tier {item.spec.tier.value} {item.spec.tier.label}", fg=_tier_colour(item)
            )
        answer = typer.prompt(
            "   Provider (number or id; empty to keep)", default="", show_default=False
        )
        if answer.strip():
            try:
                choice = select.resolve(found, answer=answer)
            except select.SelectionError as exc:
                typer.secho(f"   {exc}", fg=typer.colors.RED, err=True)
                raise typer.Exit(code=1) from exc
            set_value(None, "provider", choice.provider.id, config_file)
            typer.secho(f"   {choice.provider.name}", fg=typer.colors.GREEN)

    typer.secho(f"\nConfig: {config_file or config_path()}", fg=typer.colors.BRIGHT_BLACK)
    typer.secho(f"Key:    {credentials_path()}", fg=typer.colors.BRIGHT_BLACK)
    typer.secho("Check it all with: jarvis doctor", fg=typer.colors.BRIGHT_BLACK)


def _tier_colour(item: DetectedProvider) -> str:
    return {
        Tier.ACP: typer.colors.GREEN,
        Tier.JSONL: typer.colors.CYAN,
        Tier.PTY: typer.colors.YELLOW,
    }[item.spec.tier]


@app.command("say")
def say_cmd(
    text: Annotated[str, typer.Argument(help="Text to speak.")],
    voice: Annotated[
        str | None,
        typer.Option("--voice", "-v", help="Voice number, name or id; overrides config."),
    ] = None,
    config_file: Annotated[
        Path | None, typer.Option("--config", help="Alternate config file.")
    ] = None,
) -> None:
    """Speak a line through ElevenLabs. Checks the output half of the pipeline."""
    cfg = _load(config_file)
    asyncio.run(_say(cfg, text, voice))


async def _say(cfg: object, text: str, wanted: str | None = None) -> None:
    from jarvis.voice import voices as catalogue
    from jarvis.voice.stt import api_key
    from jarvis.voice.tts import ElevenTts, TtsError

    voice = cfg.tts.voice  # type: ignore[attr-defined]
    if wanted:
        available, _ = catalogue.catalogue(api_key())
        voice = catalogue.resolve(wanted, available)

    tts = ElevenTts(voice=voice, model=cfg.tts.model)  # type: ignore[attr-defined]
    try:
        await tts.speak(text)
        # speak() returns as soon as synthesis is under way, so wait it out.
        await tts.wait()
    except TtsError as exc:
        typer.secho(f"{exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(code=1) from exc
    finally:
        await tts.close()

    # A failure inside the task is logged, not raised: report it here so the
    # exit status tells the truth.
    if tts.failure:
        typer.secho(tts.failure, fg=typer.colors.RED, err=True)
        typer.secho("Try another voice: jarvis voices", fg=typer.colors.YELLOW, err=True)
        raise typer.Exit(code=1)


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


@app.command("update")
def update_cmd(
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Do not ask before running the plan.")
    ] = False,
    check: Annotated[
        bool, typer.Option("--check", help="Show how it would update, then stop.")
    ] = False,
) -> None:
    """Update Jarvis using whichever installer put it here."""
    from jarvis.core import update

    plan = update.detect()

    typer.secho("Update", bold=True)
    typer.echo(f"  installed via  {plan.method}")
    typer.echo(f"  current        {__version__}")
    if plan.source is not None:
        typer.echo(f"  source         {plan.source}")
    for warning in plan.warnings:
        typer.secho(f"  ! {warning}", fg=typer.colors.YELLOW)

    if not plan.possible:
        typer.echo()
        typer.secho(plan.manual, fg=typer.colors.YELLOW)
        # Not an error: a distro-managed install is a valid way to have Jarvis,
        # it just is not ours to touch.
        raise typer.Exit()

    typer.echo()
    for command in plan.commands:
        typer.secho(f"  $ {' '.join(command)}", fg=typer.colors.BRIGHT_BLACK)

    if check:
        raise typer.Exit()

    typer.echo()
    if not yes and not typer.confirm("Run this?", default=True):
        raise typer.Exit()

    for command in plan.commands:
        code = update.run(command)
        if code != 0:
            typer.secho(f"\nfailed: {' '.join(command)} (exit {code})", fg=typer.colors.RED)
            raise typer.Exit(code=code)

    after = update.installed_version()
    typer.echo()
    if after and after != __version__:
        typer.secho(f"Updated {__version__} -> {after}.", fg=typer.colors.GREEN)
    else:
        # Same version is the normal outcome of a no-op update, not a failure.
        typer.secho(f"Up to date ({after or __version__}).", fg=typer.colors.GREEN)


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
        import sounddevice  # noqa: F401

        check("sounddevice", True, "installed")
    except Exception as exc:  # pragma: no cover - depends on the environment
        check("sounddevice", False, f"missing ({type(exc).__name__}); install jarvis[voice]")

    typer.secho("\nCredentials", bold=True)
    from jarvis.core.credentials import credentials_path, masked
    from jarvis.voice.stt import API_KEY_ENV, api_key

    key = api_key()
    where = "environment" if os.environ.get(API_KEY_ENV) else str(credentials_path())
    check(
        API_KEY_ENV,
        bool(key),
        f"{masked(key)} from {where}"
        if key
        else "unset -- run jarvis setup, or stay text-only",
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
    # `jarvis` with no arguments behaves like `jarvis start`, per the spec.
    ctx.invoke(start_cmd)


def main() -> None:
    app()


if __name__ == "__main__":  # pragma: no cover
    main()
