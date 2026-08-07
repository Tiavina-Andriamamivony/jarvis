# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A **voice overlay** for coding agents that are already installed on the machine
(Claude Code, Codex CLI, OpenCode, Gemini CLI, Bonsai). Not a new agent. Jarvis
detects installed providers, launches one as a subprocess in the current
directory, and opens a two-column TUI: voice left, provider right.

The docs are in French; code, comments, commit messages and tests are in
English. Keep it that way. The READMEs are the exception: English first
(`README.md`) with a French mirror (`README.fr.md`), cross-linked at the top.

## Commands

```bash
uv sync --extra voice --extra ui   # PortAudio + WebSockets, then Textual

uv run pytest                     # 294 tests, no network
uv run pytest tests/test_manager.py::test_a_sentence_spoken_mid_turn_waits_for_the_turn_to_end
uv run pytest -m integration      # opt-in: drives the real installed binaries
uv run ruff check src tests
uv run ruff format src tests
uv run mypy src tests             # strict, and it must stay clean
```

`addopts = "-m 'not integration'"` excludes the integration marker by default,
so `-m integration` is the only way to reach the real binaries. Without the
extras the voice and UI tests `skip` (via `pytest.importorskip`) rather than
fail, so the suite stays green on a machine with no PortAudio.

Every phase ends on a demo command you can judge yourself: `jarvis providers`,
`jarvis send -p claude "..."`, `jarvis listen`, `jarvis say "..."`, `jarvis`.

## The one structural rule

**Everything goes through the bus.** No subsystem calls another directly. The UI
never holds a provider, voice never touches the UI, a plugin touches neither
(ADR-0005).

```
   voice ──VoiceText(final)──▶ bus ──▶ manager ──▶ provider.send_prompt()
   provider ──stream()───────▶ manager ──▶ bus ──▶ ui, plugins
                                       └──▶ voice.say()
```

Breaking this is how the codebase stops being testable: everything below is
verified headless because the seam is the bus, not a widget.

- `core/events.py` — typed events, one frozen dataclass each, plus `EventBus`
  with a bounded queue **per subscriber**. `publish()` never blocks: on a full
  queue it drops. `lossy` marks "latest value wins" events (`AudioLevel`, a
  partial `VoiceText`) which may be dropped; a `ProviderOutput` delta never is,
  because deltas accumulate. `await bus.drain()` in tests — the bus delivers on
  its own tasks, so an assertion right after `publish()` races it.
- `core/manager.py` — the only thing that holds both a provider and a voice
  session. Serialises turns: a second utterance mid-turn is held, not
  interleaved into the agent's stdin, and the last one wins. Voice failures
  degrade (a `[voice off: ...]` log on the bus); provider failures raise.
- `ui/tui.py` — a pure bus consumer. Bus handlers run on the bus's tasks, so
  they only `call_later` onto Textual's message loop; never mutate a widget from
  a bus handler.

## Provider tiers (ADR-0002)

One adapter per transport, never per vendor:

| Tier | Transport | Providers | Notes |
|---|---|---|---|
| A | ACP, JSON-RPC 2.0 over stdio | Gemini CLI, OpenCode | full: sessions, diffs, permissions |
| B | proprietary JSONL | Claude Code, Codex CLI | see below |
| C | PTY | Bonsai | phase 5, labelled degraded |

Tier B is two subclasses of one adapter because the lifecycles genuinely differ:
Claude Code keeps stdin open across turns (`stream-json`), Codex spawns one
process per turn (`exec --json`) and threads state through `thread_id`. Codex
also waits for stdin EOF before starting its turn — this froze every real turn
while the whole fake-agent suite stayed green, which is why the integration
tests exist.

Gemini CLI and Codex CLI are driven correctly but refused upstream by their
accounts on the reference machine. Their messages are relayed verbatim, and the
integration tests treat them as `skip`, not failure.

## Voice (ADR-0003)

Local VAD is the **single authority** on when an utterance ends — ElevenLabs
runs with `commit_strategy=manual`. Silence sends; there is no Enter key. Three
reasons a network round-trip can't cover: not uploading a room's silence all
day, a vu-meter at millisecond resolution, instant barge-in.

The `ELEVENLABS_API_KEY` comes from the environment first, then
`~/.config/jarvis/credentials` (0600, written via `os.open` so there is no
world-readable window). **Never** `config.toml` — that ends up in a dotfiles
repo. `jarvis setup` writes the credentials file; nothing else may.

## Terminal facts, measured not assumed

ADR-0004 predicted two keyboard collisions. Both were measured through a real
`pty.fork()` and both predictions were wrong in different directions:

- `Ctrl+M` is **unreachable**, not ambiguous: it is byte-identical to `Enter`
  (`\r`) and Textual resolves that byte to `enter`, so a `ctrl+m` binding never
  fires. `F2` is the alias that works.
- `Ctrl+S` **does** arrive: Textual clears `IXON`/`IXOFF` on the tty itself.
  `F3` is kept anyway, because a multiplexer can re-enable flow control
  upstream.

Textual's test pilot injects keys directly, so `pilot.press()` proves nothing
about the terminal. If a future claim depends on what bytes a terminal
delivers, measure it through a PTY.

Two more Textual gotchas already paid for: `Static.renderable` is gone in
Textual 8, so widgets keep their own plain-text mirror (`ProviderOut._blocks`)
rather than being read back as a document model; and every `MessagePump` already
has `log`, so a widget method named `log` shadows the framework's own logging
(hence `ProviderOut.note`).

## Conventions

- Python 3.11+, `src/` layout, `from __future__ import annotations` everywhere.
- ruff line-length 96, `E,F,I,UP,B,SIM,RUF`. mypy strict over `src` **and**
  `tests`.
- Test names are sentences: `test_a_sentence_spoken_mid_turn_waits_for_the_turn_to_end`.
- Tests drive **fake agents speaking the real protocols**, captured from the
  installed binaries — not mocks of what the adapter assumes.
- Comments explain the decision, not the mechanics. A comment that restates the
  line above it is noise; one that records why the obvious version was rejected
  is the point.
- No speculative abstraction: nothing is written before the phase that uses it.
  `numpy` was removed because raw PCM takes bytes and the RMS is one loop.
- One commit per change, English conventional commits.

## Where to look

`docs/ROADMAP.md` for the phase you are in and what was measured in each;
`docs/adr/` for the seven decisions and their accepted trade-offs;
`docs/PROVIDERS.md` for the measured capability matrix.

Phases 0–4 are done. Phase 5 is the trust boundary (permissions panel, cancel
window, TTS ducking) and tier C; phase 6 is plugins and packaging.
