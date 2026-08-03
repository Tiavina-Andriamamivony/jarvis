# Plan de développement

Une phase = un incrément vérifiable, testé et démontrable seul. Chaque phase se
termine par une commande que vous pouvez lancer pour juger le résultat vous-même.
Rien de spéculatif : aucune abstraction n'est écrite avant la phase qui l'utilise.

Attente de validation à la fin de chaque phase.

## Phase 0 — Conception ✅

ADR 0001–0007, matrice de capacités mesurée, schéma, arborescence, ce plan.

## Phase 1 — Socle : config, event bus, détection ✅

Le squelette et la partie la moins risquée, mais celle dont tout dépend.

- `pyproject.toml`, outillage (`uv`, `ruff`, `mypy`, `pytest-asyncio`).
- `core/config.py` — pydantic + TOML, précédence, secrets hors fichier.
- `core/events.py` — événements typés, bus, files bornées, isolation des erreurs.
- `providers/registry.py` — détection par `shutil.which`, descripteurs, tiers.
- `cli/` — `jarvis providers`, `jarvis config`, `jarvis doctor`.

Tests : précédence de configuration, isolation d'un abonné lent, isolation d'une
exception d'abonné, détection avec un `PATH` factice.

**Démonstration** : `jarvis providers` liste vos cinq providers avec leur tier et
leurs capacités. `jarvis doctor` vérifie audio, clés API, binaires.

## Phase 2 — Providers, sans voix ni TUI ✅

La partie la plus risquée, faite tôt et validée en isolation.

- `core/executor.py` — subprocess asyncio, lecture de flux, arrêt propre.
- `providers/base.py` — protocole `Provider`, `ProviderCapabilities`.
- `providers/acp/` — tier A : handshake, `session/new`, `session/prompt`,
  `session/update`, `session/cancel`, callbacks `fs/*`.
- `providers/claude/`, `providers/codex/` — tier B, avec la différence de cycle de
  vie assumée (stdin maintenu vs un process par tour + `thread_id`).

Tests : fixtures JSONL/JSON-RPC enregistrées depuis les vrais binaires → aucun
réseau en CI. Test d'intégration marqué, exécuté à la demande contre les binaires
réels.

**Démonstration** : `jarvis send --provider opencode "..."` streame la réponse en
texte brut.

Résultat mesuré sur la machine de référence : OpenCode (tier A) et Claude Code
(tier B) répondent de bout en bout. Gemini CLI et Codex CLI sont pilotés
correctement mais refusés en amont par leur compte — Gemini renvoie « This client
is no longer supported », Codex « The 'gpt-5.3-codex' model is not supported when
using Codex with a ChatGPT account ». Les deux messages sont affichés tels quels,
et les tests d'intégration les traitent comme un `skip`, pas comme un échec.

Le test d'intégration tier B a payé son écriture immédiatement : `codex exec`
attend l'EOF de stdin avant de démarrer son tour, ce qui figeait chaque tour réel
alors que toute la suite sur agents factices restait verte.

## Phase 3 — Vocal ✅

- `voice/capture.py`, `voice/vad.py` — 20 ms, `webrtcvad`, machine à états.
- `voice/stt.py` — WebSocket Scribe v2 Realtime, commit manuel, partiels.
- `voice/tts.py` — TTS streaming, découpage par phrases, coupure sur barge-in.
- Reconnexion à backoff, dégradation propre sans clé API.

Tests : machine à états VAD sur des blocs PCM synthétiques (silence, parole,
parole hachée) sans matériel ; protocoles STT/TTS contre un faux serveur
WebSocket.

**Démonstration** : `jarvis listen` affiche le vumètre et les transcripts en
console. `jarvis say "..."` vocalise. Vérifiable au casque.

Vérifié sur la machine de référence : la capture réelle tourne (100 trames de
640 octets, aucune perte, parole détectée par `webrtcvad`). Sans
`ELEVENLABS_API_KEY`, les deux commandes s'arrêtent sur un message clair au lieu
de planter — le vocal se dégrade, le pilotage reste entier. Les protocoles STT et
TTS sont testés contre un vrai serveur WebSocket local aux formats de message
documentés, donc sans réseau ni clé.

`numpy` a été retiré des dépendances : les flux PCM bruts prennent des octets et
le RMS du vumètre tient en une boucle.

## Phase 4 — TUI ✅

- `core/manager.py` — une session : un provider, une boucle vocale, le bus entre
  les deux. Écrit avant la TUI parce qu'une UI ne tient pas de provider
  (ADR-0005), donc il se teste sans terminal.
- `ui/tui.py` — split vertical, thème `iron` en `.tcss`.
- `ui/widgets/` — état micro, vumètre, transcript, sortie provider, tool calls.
  Le panneau de permissions reste en phase 5 : la demande est affichée et déjà
  refusée en amont.
- Raccourcis en données (`ui/keys.py`), dont la vérification des collisions de
  terminal annoncées en ADR-0004 sur CachyOS.
- Conversion ANSI → Rich pour la sortie tier C.

Tests : pilote de test Textual, sans TTY réel.

Collisions mesurées à travers un vrai `pty.fork()`, et le résultat diffère de la
prédiction dans les deux sens :

```
octets envoyés :  \r    \x13    \x0d    \x1bOQ  \x1bOR
touches reçues : enter  ctrl+s  enter    f2      f3
```

`Ctrl+M` est **inatteignable**, pas seulement ambigu : Textual résout `\r` en
`enter`, donc une liaison `ctrl+m` ne se déclenche jamais. `Ctrl+S` **arrive** :
Textual efface `IXON`/`IXOFF` sur le tty, donc XOFF n'atteint pas la discipline
de ligne. Les alias `F2`/`F3` sont ce qui rend le mute et le micro réellement
joignables, et `F3` reste utile parce qu'un multiplexeur peut réactiver le
contrôle de flux en amont.

`Ctrl+S` désarme sans démonter la session : la socket et le micro restent
ouverts, le vumètre bouge encore, plus rien n'est téléversé — sinon chaque
silence coûterait une reconnexion.

**Démonstration** : `jarvis` — expérience complète, parole → agent → voix.
Vérifié contre le vrai binaire Claude Code : la HUD affiche
`Claude Code · ready` et rend la réponse dans le panneau de droite.

## Phase 5 — Frontière de confiance et tier C

Volontairement après une TUI fonctionnelle : ces éléments ont besoin d'un endroit
où s'afficher.

- Panneau de permissions ACP, mot de confirmation distinct pour le destructif.
- Fenêtre d'annulation avant envoi, indicateur de mode auto-approbation.
- Pause du TTS quand le micro est armé (mode haut-parleurs).
- `providers/bonsai/` — PTY, avertissement de téléversement relayé, étiquette
  « dégradé ».

**Démonstration** : une demande destructrice exige une confirmation explicite ;
Bonsai n'est jamais lancé sans que son avertissement soit vu.

## Phase 6 — Plugins et distribution

- Chargeur `importlib`, contrat `setup(bus, config)`, opt-in explicite.
- Un plugin de référence (`git.py`) pour valider le contrat de bout en bout.
- README, `--help` soigné, `PKGBUILD` Arch, publication PyPI, CI.

**Démonstration** : `uv tool install jarvis` sur une machine propre.

## Ordre et justification

Le risque est traité en premier (providers en phase 2, avant tout habillage) et
l'agrément en dernier. Chaque phase produit un binaire utilisable : même après la
phase 2, `jarvis send` a une valeur propre.

## Hors périmètre v1

Windows (PTY et audio divergent trop), STT/TTS locaux (les interfaces le
permettent, la v1 ne le livre pas), multi-provider simultané, sessions distantes.
