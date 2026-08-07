<div align="center">

# Jarvis

> Voice control for AI coding agents.

**Your voice is the fastest interface for your coding agent.**

A lightweight voice layer for Claude Code, OpenCode, Gemini CLI and Codex CLI —
the coding agents you already have installed. Not a new agent: an ear, a voice
and a HUD for the ones already on your machine.

[![Python](https://img.shields.io/badge/python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org)
[![Licence MIT](https://img.shields.io/badge/licence-MIT-black)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-291%20passed-2ea043)](tests/)
[![mypy strict](https://img.shields.io/badge/mypy-strict-1f6feb)](pyproject.toml)
[![Phase](https://img.shields.io/badge/phase-5%2F6-f0883e)](docs/ROADMAP.md)

[Demo](#demo) · [Quick start](#quick-start) · [Supported agents](#supported-agents) ·
[Architecture](#architecture) · [Documentation](docs/ARCHITECTURE.md) ·
[Issues](https://github.com/Tiavina-Andriamamivony/jarvis/issues)

[🇫🇷 Lire en français](README.fr.md)

</div>

---

## Why Jarvis?

You already have an agent that codes very well. What you don't have is a way to
talk to it while you look elsewhere — an app, a spec, a colleague. Every agent
reinvents its own interface, none share yours, and none listen.

Jarvis doesn't replace anything. It sits **in front of** your agent, without ever
getting between it and your code.

Control your coding agent while:

- Looking at your application
- Reading documentation
- Reviewing logs
- Keeping your hands on the keyboard

## Features

- **Voice input** — local VAD decides when a sentence ends; silence sends. No
  button, no Enter key.
- **Spoken responses** — streaming text-to-speech, interrupted instantly by
  barge-in.
- **Multi-agent** — one interface for Claude Code, OpenCode, Gemini CLI and
  Codex CLI, whatever is installed on your machine.
- **`jarvis send`** — a full text workflow, no voice or TUI required.
- **Trust boundary** — a permission panel (ACP), a cancel window before a spoken
  sentence is sent, and a distinct confirmation word for destructive orders.
- **Local-first** — capture, VAD, config and credentials stay on your machine.
- **Extensible** — tier A (ACP) adapters need no new code: one descriptor entry.

## Demo

![Jarvis demo](./assets/demo.gif)

*Recording a real turn with Claude Code — coming soon. Meanwhile, here is the
two-column HUD:*

```
┌───────────────────────┬────────────────────────────────┐
│  VOICE                │  PROVIDER                      │
│                       │                                │
│  🎤 Listening         │  Claude Code · thinking        │
│  ▁▂▄▆█▆▄▂▁            │                                │
│                       │  ⏺ Read  src/api/routes.py     │
│  « Create a POST      │  ⏺ Edit  src/api/routes.py     │
│    /users endpoint »  │                                │
│                       │  + @app.post("/users")         │
│  transcript live      │  + async def create_user(...   │
└───────────────────────┴────────────────────────────────┘
  ^C quit   f2 mute   ^P provider   f3 mic   ^L clear
```

## Quick start

**Prerequisites** — Python 3.11+, `libportaudio` (Arch: `pacman -S portaudio`),
and at least one coding agent installed.

```bash
uv tool install "jarvis-cli[voice,ui]"   # or: pipx install "jarvis-cli[voice,ui]"
jarvis setup                             # API key, voice, default provider
jarvis doctor                            # checks binaries, audio, keys
```

The two extras are deliberately separate: `voice` pulls in PortAudio and
WebSockets, `ui` pulls in Textual. Without `ui`, everything still works from the
command line (`jarvis send`); without `voice`, the HUD runs on the keyboard.

`jarvis setup` asks three questions, all skippable. The ElevenLabs key goes to
`~/.config/jarvis/credentials` with `0600` permissions — **never** in
`config.toml`, which ends up in a dotfiles repo. The environment still wins:

```bash
export ELEVENLABS_API_KEY=sk_...    # takes precedence over the file
```

Without a key everything still works: voice degrades, control stays whole.

### One-turn text workflow

```bash
jarvis send -p claude "Explain the error in this traceback"
```

## Supported agents

None of these agents share a common contract. That's not an assumption: every
binary was run and its protocol captured
([PROVIDERS.md](docs/PROVIDERS.md)).

| Agent | Protocol | Tier | Streaming | Session | Permissions | Status |
|---|---|:--:|:--:|:--:|:--:|---|
| **Claude Code** | `stream-json` bidirectional | B | ✅ token | ✅ | — | ✅ Tested |
| **OpenCode** | ACP · JSON-RPC 2.0 / stdio | A | ✅ token | ✅ | ✅ | ✅ Tested |
| **Gemini CLI** | ACP · JSON-RPC 2.0 / stdio | A | ✅ token | ✅ | ✅ | ⚠️ Account-dependent |
| **Codex CLI** | `exec --json`, one turn / process | B | ✅ event | `thread_id` | — | ⚠️ Account-dependent |
| **Bonsai** | no headless mode — PTY | C | raw | ✅ | — | 🔜 Phase 5 |

**Tier A is the extension path.** Adding an ACP agent (Zed, JetBrains, Kiro…)
needs no logic at all — one descriptor entry, the adapter already exists.

Gemini CLI and Codex CLI are driven correctly but refused upstream by their
accounts on the reference machine. Their messages are relayed verbatim, not
polished into a bug.

## Commands

| Command | Role |
|---|---|
| `jarvis` | provider picker, then a full session |
| `jarvis start --no-voice` | the HUD with keyboard only, no mic |
| `jarvis setup` | API key, voice, default provider in one pass |
| `jarvis providers` | what's installed, with tier and measured capabilities |
| `jarvis send -p claude "..."` | one turn, plain text, no voice or TUI |
| `jarvis listen` | live vu-meter and transcripts, no provider |
| `jarvis say "..."` | speaks one line, checks audio output |
| `jarvis voices` | lists available voices for your key, picks one |
| `jarvis doctor` | diagnostics: binaries, PortAudio, keys, Python |
| `jarvis config` | effective configuration after all precedences |

### Configuration

`~/.config/jarvis/config.toml`, fully optional:

```toml
provider = "claude"
tts      = true
voice    = "EXAVITQu4vr4xnSDxMaL"   # an *id*, not a name: `jarvis voices`
theme    = "iron"

[vad]
silence_ms = 700        # silence before automatic send

[providers.claude]
args = ["--model", "opus"]
```

Precedence: defaults < file < environment (`JARVIS_*`) < CLI options.

## Privacy and security

A tool that listens to your microphone and sends commands to a coding agent owes
you a precise answer. Here it is:

**Stays on your machine**
- Capture and voice-activity detection (VAD) run locally — audio never leaves
  until you have finished speaking.
- Configuration and the ElevenLabs API key (`~/.config/jarvis/credentials`,
  `0600`).
- The event bus is in-process. No telemetry, no account, no cloud.

**Leaves your machine**
- Speech-to-text and text-to-speech go over a WebSocket to **ElevenLabs** — only
  while you speak, or while Jarvis speaks to you.
- Prompts go to the coding agent you chose, under that agent's own data policy
  (Claude Code, OpenCode, …).

**The trust boundary**
- Jarvis **never** answers a permission request on your behalf
  ([ADR-0007](docs/adr/0007-voice-trust-boundary.md)).
- A destructive order requires a distinct confirmation word, and a spoken
  sentence sits in a cancel window before it is sent.

## Architecture

```
        voice                  core                 providers
   ┌───────────┐      ┌────────────────┐      ┌──────────────────┐
   │  capture  │      │                │      │  tier A · ACP    │
   │    VAD    │─────▶│   event bus    │◀────▶│  tier B · JSONL  │
   │  STT/TTS  │      │    (typed)     │      │  tier C · PTY    │
   └───────────┘      └────────┬───────┘      └──────────────────┘
                               │
                     ┌─────────┴────────┐
                     │   TUI · plugins  │
                     └──────────────────┘
```

One structural rule: **everything goes through the bus.** No subsystem calls
another. The UI never touches a provider, voice never touches the UI, a plugin
touches neither. Every event is **typed** — a misspelled event name is a type
error, not a silently dead subscription.

Key decisions, and why:

- **Python only, no Node hybrid.** Every provider boundary is already JSON over
  stdio; a Node bridge adds no capability, only another runtime to supervise.
  [ADR-0001](docs/adr/0001-language-and-runtime.md)
- **Local VAD, despite ElevenLabs' server VAD.** Don't upload a room's silence
  all day, feed the vu-meter at millisecond resolution, cut barge-in instantly —
  three reasons a network round-trip can't cover.
  [ADR-0003](docs/adr/0003-voice-pipeline.md)
- **Per-subscriber bounded queues.** A slow plugin fills its own queue and freezes
  nobody. Cosmetic events are marked losable; a text delta never is.
  [ADR-0005](docs/adr/0005-event-bus.md)
- **Voice is a trust boundary.** An open mic wired to an agent that writes to
  disk. Jarvis never answers a permission request for you.
  [ADR-0007](docs/adr/0007-voice-trust-boundary.md)

## Roadmap

| Phase | Content | Status |
|---|---|:--:|
| 0–4 | design, ADRs, bus, adapters, voice, TUI | ✅ |
| 5 | trust boundary: permission panel, cancel window, TTS ducking, tier C | ◐ in progress |
| 6 | plugins, packaging (Arch PKGBUILD, PyPI), CI | ◻ |

Permission panel and cancel window are shipped. Validated end-to-end on the
reference machine: OpenCode and Claude Code answer via `jarvis send`.

## Contributing

```bash
git clone https://github.com/Tiavina-Andriamamivony/jarvis.git && cd jarvis
uv sync --extra voice --extra ui

uv run pytest                 # 294 tests, no network
uv run pytest -m integration  # against the real installed binaries
uv run ruff check src tests
uv run mypy src tests         # strict
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for conventions. The tests drive **fake
agents speaking the real protocols**, captured from the installed binaries — not
mocks of what the adapter assumes.

## Documentation

| Document | Content |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | diagram, a speech turn's flow, responsibilities |
| [PROVIDERS.md](docs/PROVIDERS.md) | measured capability matrix, tiers, extension |
| [ROADMAP.md](docs/ROADMAP.md) | phases, tests and demo of each |
| [TREE.md](docs/TREE.md) | target tree, one file per phase |
| [adr/](docs/adr/) | the seven decisions and their accepted trade-offs |

## Platforms

Arch Linux / CachyOS first, then Ubuntu, Fedora, macOS. Windows is out of scope
for v1: PTY and audio diverge too much there to keep the same promise.

## License

[MIT](LICENSE)
