"""Builds the right adapter for a detected provider.

The one place that maps a provider to an implementation. Everything upstream
holds only the :class:`~jarvis.providers.base.Provider` interface, which is what
keeps the core free of provider names (ADR-0002).
"""

from __future__ import annotations

from pathlib import Path

from jarvis.providers.acp.adapter import AcpProvider
from jarvis.providers.base import Provider, ProviderFailure
from jarvis.providers.jsonl.claude import ClaudeProvider
from jarvis.providers.jsonl.codex import CodexProvider
from jarvis.providers.registry import DetectedProvider, Tier

# Tier B providers need a per-provider class because their lifecycles differ.
# Tier A needs none: one adapter serves every ACP agent, present or future.
_JSONL_CLASSES = {
    "claude": ClaudeProvider,
    "codex": CodexProvider,
}


def build(detected: DetectedProvider, cwd: Path | None = None) -> Provider:
    """Return an adapter for ``detected``.

    Raises:
        ProviderFailure: the tier has no adapter yet (Bonsai's PTY, phase 5).
    """
    tier = detected.spec.tier

    if tier is Tier.ACP:
        return AcpProvider(detected, cwd)

    if tier is Tier.JSONL:
        adapter = _JSONL_CLASSES.get(detected.id)
        if adapter is None:
            raise ProviderFailure(f"no adapter for tier B provider {detected.id!r}")
        built: Provider = adapter(detected, cwd)
        return built

    raise ProviderFailure(f"{detected.name} needs a pseudo-terminal, which arrives in phase 5")
