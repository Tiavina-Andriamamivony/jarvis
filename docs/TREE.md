# Arborescence cible

Structure conforme à la spécification, ajustée sur deux points que les mesures ont
imposés : `providers/` est organisé par **tier** (ADR-0002) plutôt qu'un module
plat par provider, et `voice/` sépare la capture du VAD.

Aucun fichier n'est créé avant la phase qui l'utilise. Les `(phase N)` indiquent
quand chacun apparaît.

```
jarvis/
├── pyproject.toml               uv · ruff · mypy · pytest            (1)
├── README.md
├── docs/
│   ├── ARCHITECTURE.md          schéma et flux                       (0) ✅
│   ├── PROVIDERS.md             matrice mesurée                      (0) ✅
│   ├── ROADMAP.md               plan de phases                       (0) ✅
│   ├── TREE.md                  ce fichier                           (0) ✅
│   └── adr/0001…0007.md         décisions                            (0) ✅
│
├── src/jarvis/
│   ├── __init__.py
│   ├── __main__.py              python -m jarvis                     (1)
│   │
│   ├── cli/
│   │   ├── app.py               Typer : start · providers · doctor   (1)
│   │   └── select.py            sélection interactive du provider    (1)
│   │
│   ├── core/
│   │   ├── config.py            pydantic + TOML, précédence          (1)
│   │   ├── events.py            événements typés + bus               (1)
│   │   ├── manager.py           cycle de vie de session, routage     (2)
│   │   └── executor.py          subprocess asyncio, arrêt propre     (2)
│   │
│   ├── providers/
│   │   ├── base.py              Provider (Protocol) · Capabilities   (2)
│   │   ├── registry.py          détection · descripteurs · tiers     (1)
│   │   ├── acp/                 ── TIER A ──
│   │   │   ├── adapter.py       JSON-RPC 2.0 / stdio                 (2)
│   │   │   ├── protocol.py      modèles de messages                  (2)
│   │   │   └── descriptors.py   gemini · opencode (données pures)    (2)
│   │   ├── jsonl/               ── TIER B ──
│   │   │   ├── adapter.py       base JSONL commune                   (2)
│   │   │   ├── claude.py        stream-json bidirectionnel           (2)
│   │   │   └── codex.py         exec --json, 1 tour/process          (2)
│   │   └── pty/                 ── TIER C ──
│   │       ├── adapter.py       pseudo-terminal · scraping ANSI      (5)
│   │       └── bonsai.py        + avertissement de téléversement     (5)
│   │
│   ├── voice/
│   │   ├── capture.py           sounddevice, blocs 20 ms             (3)
│   │   ├── vad.py               webrtcvad + machine à états          (3)
│   │   ├── stt.py               Scribe v2 Realtime (WebSocket)       (3)
│   │   └── tts.py               ElevenLabs streaming + barge-in      (3)
│   │
│   ├── ui/
│   │   ├── tui.py               application Textual, split vertical  (4)
│   │   ├── theme.tcss           thème iron, fond noir                (4)
│   │   ├── keys.py              raccourcis déclaratifs               (4)
│   │   └── widgets/
│   │       ├── mic_status.py    état micro + vumètre                 (4)
│   │       ├── transcript.py    live + historique                    (4)
│   │       ├── provider_out.py  flux · tool calls · logs             (4)
│   │       ├── diff_view.py     diff colorisé (si capacité)          (4)
│   │       └── permission.py    confirmation explicite               (5)
│   │
│   └── plugins/
│       ├── loader.py            importlib, opt-in, isolation         (6)
│       └── builtin/git.py       plugin de référence                  (6)
│
└── tests/
    ├── conftest.py              bus factice, faux WebSocket          (1)
    ├── fixtures/                flux JSONL/JSON-RPC enregistrés      (2)
    ├── test_config.py                                                (1)
    ├── test_events.py                                                (1)
    ├── test_registry.py                                              (1)
    ├── providers/                                                    (2)
    ├── voice/                                                        (3)
    └── ui/                                                           (4)
```

## Notes

**`src/` layout** — impose de tester le paquet installé, pas l'arborescence
locale : les erreurs de packaging apparaissent en CI, pas chez l'utilisateur.

**`providers/acp/descriptors.py`** — Gemini et OpenCode y sont de la **donnée**, pas
du code. Ajouter un agent ACP se réduit à une entrée dans ce fichier ; c'est la
propriété d'extensibilité de l'ADR-0002 rendue visible dans l'arborescence.

**`tests/fixtures/`** — flux capturés depuis les vrais binaires. La CI teste le
parsing sans réseau, sans clé API et sans agent installé.

**`capture.py` séparé de `vad.py`** — la spécification prévoyait un seul `vad.py`.
La capture est du matériel, le VAD est un algorithme pur : séparés, le VAD se
teste sur du PCM synthétique sans micro.
