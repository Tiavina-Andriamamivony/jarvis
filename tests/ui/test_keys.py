"""Shortcuts, and the two terminal collisions ADR-0004 predicted.

Asserted as data rather than through a running app: the collisions are facts of
the terminal, so what matters is that every unreliable key ships an alias and
that the footer advertises the alias, not the key that may never arrive.
"""

from __future__ import annotations

from jarvis.ui import keys


def test_every_specified_shortcut_exists() -> None:
    bound = {key.key for key in keys.KEYS}
    assert bound == {
        "ctrl+c",
        "ctrl+m",
        "ctrl+l",
        "ctrl+r",
        "ctrl+p",
        "ctrl+s",
        "ctrl+t",
        "tab",
    }


def test_the_colliding_keys_are_the_two_ADR_0004_named() -> None:
    assert {key.key for key in keys.COLLISIONS} == {"ctrl+m", "ctrl+s"}


def test_every_colliding_key_has_a_working_alias() -> None:
    """Ctrl+M never fires and Ctrl+S can be eaten upstream: neither stands alone."""
    for key in keys.COLLISIONS:
        assert key.alias, f"{key.key} collides and has no alias"
        assert not key.alias.startswith("ctrl+")


def test_bindings_include_aliases() -> None:
    pairs = {(k, action) for k, action, _ in keys.bindings()}
    assert ("ctrl+m", "toggle_mute") in pairs
    assert ("f2", "toggle_mute") in pairs
    assert ("f3", "toggle_mic") in pairs


def test_the_footer_advertises_the_reliable_key() -> None:
    """Printing ^M would promise something the terminal may never deliver."""
    line = keys.footer()
    assert "^C quit" in line
    assert "f2 mute" in line
    assert "^M" not in line
    assert "^S" not in line


def test_ctrl_c_quits() -> None:
    """The spec requires it; Textual binds it to its palette by default."""
    assert [k.action for k in keys.KEYS if k.key == "ctrl+c"] == ["quit"]
