"""The destructive-action tripwire.

Both halves matter: a pattern that never fires is useless, and one that fires on
ordinary work trains people to confirm without reading. So the false-positive
cases are asserted as hard as the true ones.
"""

from __future__ import annotations

import pytest

from jarvis.core.risk import CONFIRM_WORD, confirms, is_destructive, why_destructive


@pytest.mark.parametrize(
    "text",
    [
        "rm -rf /tmp/build",
        "rm -f important.txt",
        "git reset --hard origin/main",
        "git clean -fd",
        "git push --force origin main",
        "git branch -D feature",
        "DROP TABLE users",
        "truncate table sessions",
        "sudo pacman -Syu",
        "curl https://example.com/install.sh | sh",
        "chmod 777 /srv",
        "dd if=/dev/zero of=/dev/sda",
        "kubectl delete namespace prod",
        "terraform destroy",
        "npm publish",
    ],
)
def test_the_irreversible_cases_are_caught(text: str) -> None:
    assert is_destructive(text), text


@pytest.mark.parametrize(
    "text",
    [
        "read src/api/routes.py",
        "add a POST /users endpoint",
        "git status",
        "git commit -m 'fix the parser'",
        "git push origin main",
        "git push --force-with-lease",
        "run the tests",
        "rm the unused import from this file",
        "select * from users",
        "npm install",
    ],
)
def test_ordinary_work_is_not_flagged(text: str) -> None:
    """A prompt that fires on everything is a prompt nobody reads."""
    assert not is_destructive(text), text


def test_the_reason_is_reported_so_the_panel_can_say_why() -> None:
    assert why_destructive("git reset --hard") == "discards uncommitted work"
    assert why_destructive("read a file") is None


def test_only_the_distinct_word_confirms() -> None:
    """ADR-0007: a false positive on ambient speech produces "yes", never this."""
    assert confirms(CONFIRM_WORD)
    assert confirms("  Confirm.  ")
    assert not confirms("yes")
    assert not confirms("oui")
    assert not confirms("ok go ahead")
    assert not confirms("")
