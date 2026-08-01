"""Shared helpers for the provider tests."""

from __future__ import annotations

from collections.abc import Callable

import pytest

# Refusals that say "your account", not "your adapter". Failing on these would
# report a bug that does not exist: Gemini CLI currently answers the handshake
# with "This client is no longer supported", and Codex rejects its own default
# model on a ChatGPT account.
_ACCOUNT_MARKERS = (
    "no longer supported",
    "not supported when using",
    "authenticate",
    "login",
    "unauthorized",
    "quota",
    "subscription",
)


@pytest.fixture
def skip_if_account_problem() -> Callable[[Exception], None]:
    """Return a guard that skips on an account refusal rather than a protocol one.

    A fixture rather than an importable helper: the integration modules are not a
    package, so pytest's own injection is the only sharing mechanism that works
    without path tricks.
    """

    def guard(exc: Exception) -> None:
        text = str(exc).lower()
        if any(marker in text for marker in _ACCOUNT_MARKERS):
            pytest.skip(f"provider account/auth state prevents this check: {exc}")

    return guard
