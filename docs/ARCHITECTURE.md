# Architecture — Jarvis CLI

Jarvis est une **surcouche vocale** pour les agents IA en ligne de commande déjà
installés. Il n'implémente aucun agent : il écoute, transcrit, transmet, affiche
et vocalise. Le provider reste maître de bout en bout.

## Vue d'ensemble

```
                        ┌─────────────────────────────────────┐
   micro ───────────────▶│  voice/  (asyncio)                 │
                        │                                     │
                        │  capture 20 ms ─▶ vad ─▶ stt (WS)   │──┐
                        │                          Scribe v2   │  │ VOICE_TEXT
                        │  tts (WS) ◀── phrases ◀───────────  │  │ AUDIO_LEVEL
   haut-parleur ◀───────│  ElevenLabs                         │◀─┤ (TTS_SPEAK)
                        └─────────────────────────────────────┘  │
                                                                 │
                        ┌─────────────────────────────────────┐  │
                        │  core/events.py    EVENT BUS        │◀─┘
                        │  typé · asyncio · files bornées     │
                        └──┬────────────┬───────────────┬─────┘
                           │            │               │
              ┌────────────▼──┐  ┌──────▼───────┐  ┌───▼────────┐
              │  ui/  Textual │  │ core/manager │  │  plugins/  │
              │               │  │              │  │  (bus seul)│
              │ ┌───────┬───┐ │  │ cycle de vie │  └────────────┘
              │ │ VOIX  │PRO│ │  │ session      │
              │ │       │VID│ │  │ routage      │
              │ │ micro │ER │ │  └──────┬───────┘
              │ │ niveau│   │ │         │
              │ │ trans-│flux│ │        ▼
              │ │ cript │diff│ │  ┌─────────────────────────────┐
              │ └───────┴───┘ │  │  providers/  Provider (Proto)│
              └───────────────┘  └──┬──────────┬────────────┬───┘
                                    │          │            │
                              ┌─────▼────┐ ┌───▼─────┐ ┌────▼────┐
                              │AcpAdapter│ │  Jsonl  │ │   Pty   │
                              │ tier A   │ │ tier B  │ │ tier C  │
                              └─────┬────┘ └───┬─────┘ └────┬────┘
                                    │          │            │
                              gemini,opencode  claude,codex  bonsai
                                 (subprocess stdio / pty)
```

Une seule règle structurelle : **tout passe par le bus**. L'UI ne parle pas aux
providers, le vocal ne parle pas à l'UI, les plugins ne parlent à personne
d'autre. Aucune flèche latérale dans le schéma ci-dessus, et c'est intentionnel.

## Flux d'un tour de parole

```
 1. utilisateur parle
 2. voice/capture        blocs PCM 20 ms          ──▶ AUDIO_LEVEL   (vumètre)
 3. voice/vad            SILENCE→SPEECH           ──▶ VOICE_START   (coupe le TTS)
 4. voice/stt            partiels via WebSocket   ──▶ VOICE_TEXT(final=False)
 5. voice/vad            ~700 ms de silence       ──▶ VOICE_STOP + commit
 6. voice/stt            transcript committé      ──▶ VOICE_TEXT(final=True)
 7. core/manager         affiche, fenêtre d'annulation
 8. core/manager         provider.send_prompt()   ──▶ COMMAND_SENT
 9. providers/*          flux normalisé           ──▶ PROVIDER_OUTPUT (deltas)
                                                      TOOL_CALL / DIFF
                                                      PERMISSION_REQUEST
10. ui/                  rendu incrémental à droite
11. voice/tts            phrases complètes        ──▶ TTS_START … TTS_END
```

Les étapes 7 et 11 sont les points de conception non évidents : l'étape 7 est la
frontière de confiance (ADR-0007), et l'étape 11 découpe par phrases parce que la
prosodie a besoin d'unités syntaxiques.

## Modules

| Module | Responsabilité | Ne fait jamais |
|---|---|---|
| `cli/` | Typer, détection, sélection du provider, amorçage | logique métier |
| `core/config.py` | TOML + pydantic, précédence des sources | contenir des secrets |
| `core/events.py` | événements typés, bus, files bornées | connaître un provider |
| `core/manager.py` | cycle de vie de session, routage | dessiner |
| `core/executor.py` | subprocess/PTY, lecture de flux, arrêt propre | interpréter le contenu |
| `providers/` | trois adaptateurs + descripteurs | toucher à l'UI |
| `voice/` | capture, VAD, STT, TTS | connaître un provider |
| `ui/` | Textual, widgets, raccourcis | appeler un provider |
| `plugins/` | extensions tierces | accéder aux internes |

## Modèle d'événements

Le modèle interne **copie la sémantique ACP** (ADR-0002) : les tiers B et C sont
traduits vers elle, jamais l'inverse. Un provider ACP traverse donc Jarvis presque
sans transformation, et ajouter un agent ACP ne demande aucune logique nouvelle.

## Capacités

Chaque adaptateur publie ses capacités mesurées ; l'UI s'adapte au lieu de
supposer. Un provider sans diff structuré affiche du texte brut plutôt qu'un
panneau vide, et le tier C est visiblement étiqueté comme dégradé.

Voir `docs/PROVIDERS.md` pour la matrice vérifiée, et `docs/adr/` pour les
décisions et leurs compromis.
