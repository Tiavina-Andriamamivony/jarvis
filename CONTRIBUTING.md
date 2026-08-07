# Contributing to Jarvis

Thanks for your interest. This project is small on purpose; a few rules keep it
testable and reviewable. The one rule that matters most is structural:

**Everything goes through the bus.** No subsystem calls another directly. The UI
never holds a provider, voice never touches the UI, a plugin touches neither. A
change that draws an arrow between two subsystems that aren't the bus and its
consumers will be sent back.

## Setup

```bash
uv sync --extra voice --extra ui   # PortAudio + WebSockets, then Textual
```

Without the extras, the voice and UI tests `skip` (via `pytest.importorskip`)
instead of failing, so the suite stays green on a machine with no PortAudio.

## Checks

```bash
uv run pytest                 # 294 tests, no network
uv run pytest -m integration  # opt-in: drives the real installed binaries
uv run ruff check src tests
uv run ruff format src tests
uv run mypy src tests         # strict, and it must stay clean
```

`addopts = "-m 'not integration'"` excludes the integration marker by default,
so `-m integration` is the only way to reach the real binaries.

## Conventions

- Python 3.11+, `src/` layout, `from __future__ import annotations` everywhere.
- Ruff line-length 96, rule set `E,F,I,UP,B,SIM,RUF`. Mypy strict over `src`
  **and** `tests`.
- **Language:** code, comments, commit messages and tests in English; docs in
  French. Keep it that way.
- **Test names are sentences:**
  `test_a_sentence_spoken_mid_turn_waits_for_the_turn_to_end`.
- Tests drive **fake agents speaking the real protocols**, captured from the
  installed binaries — not mocks of what the adapter assumes.
- **Comments explain the decision, not the mechanics.** A comment that restates
  the line above it is noise; one that records why the obvious version was
  rejected is the point.
- **No speculative abstraction.** Nothing is written before the phase that uses
  it.
- **One commit per change**, English conventional commits.

## Where to look

- `docs/ROADMAP.md` — the phase you are in and what was measured in each.
- `docs/adr/` — the seven decisions and their accepted trade-offs.
- `docs/PROVIDERS.md` — the measured capability matrix.

Phases 0–4 are done. Phase 5 is the trust boundary (permissions panel, cancel
window, TTS ducking) and tier C; phase 6 is plugins and packaging.

## Reporting a bug

Open an issue with the **measured** facts: the provider binary and its version,
your platform, and the exact command that failed. A bug report that reproduces
the failure through a fake agent speaking the protocol is ideal.
