"""Provider detection.

Descriptors are pure data. The core never learns a provider's name: detection
returns descriptors, and the manager only ever sees the ``Provider`` interface.
Adding an ACP agent means adding an entry here and nothing else (ADR-0002).

Every capability flag in this file was measured against the real binary rather
than read from documentation -- see docs/PROVIDERS.md.
"""

from __future__ import annotations

import shutil
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path


class Tier(StrEnum):
    """How a provider can be driven, in decreasing order of richness."""

    ACP = "A"  # JSON-RPC 2.0 over stdio, an open standard
    JSONL = "B"  # proprietary JSON event stream
    PTY = "C"  # no headless mode; pseudo-terminal and ANSI scraping

    @property
    def label(self) -> str:
        return {
            Tier.ACP: "ACP",
            Tier.JSONL: "JSON stream",
            Tier.PTY: "PTY (degraded)",
        }[self]


@dataclass(frozen=True, slots=True)
class Capabilities:
    """What a provider actually supports.

    The UI reads these instead of assuming: a provider without structured diffs
    shows raw text rather than an empty diff pane, and a PTY provider is visibly
    labelled as degraded.
    """

    token_streaming: bool = False
    persistent_session: bool = False
    structured_tool_calls: bool = False
    structured_diff: bool = False
    permission_prompts: bool = False
    cancellation: bool = False

    def summary(self) -> str:
        names = {
            "stream": self.token_streaming,
            "session": self.persistent_session,
            "tools": self.structured_tool_calls,
            "diff": self.structured_diff,
            "perms": self.permission_prompts,
            "cancel": self.cancellation,
        }
        return ", ".join(k for k, v in names.items() if v) or "text only"


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """Static description of a provider Jarvis knows how to drive."""

    id: str
    name: str
    tier: Tier
    # Candidate executables, in preference order. `claude-code` is an alias some
    # installs expose.
    executables: tuple[str, ...]
    # Arguments that put the binary into the machine-readable mode we measured.
    args: tuple[str, ...] = ()
    capabilities: Capabilities = field(default_factory=Capabilities)
    # Shown before the session starts when the provider does something the user
    # must consent to itself (ADR-0007).
    warning: str | None = None
    notes: str = ""


ACP_CAPS = Capabilities(
    token_streaming=True,
    persistent_session=True,
    structured_tool_calls=True,
    structured_diff=True,
    permission_prompts=True,
    cancellation=True,
)

SPECS: tuple[ProviderSpec, ...] = (
    # ---- Tier A: one adapter covers all of these ------------------------- #
    ProviderSpec(
        id="gemini",
        name="Gemini CLI",
        tier=Tier.ACP,
        executables=("gemini",),
        args=("--acp",),
        capabilities=ACP_CAPS,
        notes="Verified protocolVersion 1, loadSession, audio+image prompts.",
    ),
    ProviderSpec(
        id="opencode",
        name="OpenCode",
        tier=Tier.ACP,
        executables=("opencode",),
        args=("acp",),
        capabilities=ACP_CAPS,
        notes="Verified protocolVersion 1, session close/fork/list/resume.",
    ),
    # ---- Tier B: one subclass each --------------------------------------- #
    ProviderSpec(
        id="claude",
        name="Claude Code",
        tier=Tier.JSONL,
        executables=("claude", "claude-code"),
        args=(
            "-p",
            "--input-format",
            "stream-json",
            "--output-format",
            "stream-json",
            "--include-partial-messages",
            "--verbose",
        ),
        capabilities=Capabilities(
            token_streaming=True,
            persistent_session=True,
            structured_tool_calls=True,
            cancellation=True,
        ),
        notes="stdin stays open, so one process serves the whole session.",
    ),
    ProviderSpec(
        id="codex",
        name="Codex CLI",
        tier=Tier.JSONL,
        executables=("codex",),
        args=("exec", "--json", "--skip-git-repo-check"),
        capabilities=Capabilities(
            token_streaming=True,
            structured_tool_calls=True,
            cancellation=True,
        ),
        # One turn per process: continuity comes from thread_id, not from stdin.
        notes="One turn per process; continuity via thread_id resume.",
    ),
    # ---- Tier C: last resort --------------------------------------------- #
    ProviderSpec(
        id="bonsai",
        name="Bonsai",
        tier=Tier.PTY,
        executables=("bonsai",),
        args=("start",),
        capabilities=Capabilities(persistent_session=True),
        warning=(
            "Bonsai uploads your working directory and session data for model "
            "training. Jarvis will not answer that prompt for you."
        ),
        notes="No headless mode; driven through a pseudo-terminal.",
    ),
)


@dataclass(frozen=True, slots=True)
class DetectedProvider:
    spec: ProviderSpec
    path: Path

    @property
    def id(self) -> str:
        return self.spec.id

    @property
    def name(self) -> str:
        return self.spec.name


def _resolve(spec: ProviderSpec, path_env: str | None, command: str | None) -> Path | None:
    """Find the executable for ``spec``, honouring a config override."""
    candidates: Iterable[str] = (command,) if command else spec.executables
    for candidate in candidates:
        # An explicit path in config is used as-is; a bare name is looked up.
        direct = Path(candidate)
        if direct.is_absolute():
            if direct.is_file():
                return direct
            continue
        found = shutil.which(candidate, path=path_env)
        if found:
            return Path(found)
    return None


def detect(
    *,
    path_env: str | None = None,
    commands: Mapping[str, str | None] | None = None,
    specs: Iterable[ProviderSpec] = SPECS,
) -> list[DetectedProvider]:
    """Return installed providers, richest tier first.

    ``PATH`` is the source of truth. On the reference machine ``claude`` lives in
    an ``_npx`` cache directory, so probing conventional install prefixes
    (npm/pipx/cargo/brew/pacman) would have missed it while ``shutil.which``
    finds it. Those package managers are only useful to *suggest* a provider
    that is installed but absent from ``PATH``; they are not used to locate one.

    Args:
        path_env: ``PATH`` to search; defaults to the process environment.
        commands: per-provider executable overrides from config.
        specs: provider descriptors to consider.
    """
    overrides = commands or {}
    found: list[DetectedProvider] = []
    for spec in specs:
        resolved = _resolve(spec, path_env, overrides.get(spec.id))
        if resolved is not None:
            found.append(DetectedProvider(spec=spec, path=resolved))
    found.sort(key=lambda d: (d.spec.tier.value, d.spec.name.lower()))
    return found


def find(provider_id: str, **kwargs: object) -> DetectedProvider | None:
    """Detect a single provider by id, or ``None`` if it is not installed."""
    wanted = [s for s in SPECS if s.id == provider_id]
    if not wanted:
        return None
    matches = detect(specs=wanted, **kwargs)  # type: ignore[arg-type]
    return matches[0] if matches else None
