<div align="center">

# Jarvis

> Contrôle vocal pour agents de code IA.

**Votre voix est l'interface la plus rapide pour votre agent de code.**

Une surcouche vocale légère pour Claude Code, OpenCode, Gemini CLI et Codex CLI —
les agents de code déjà installés sur votre machine. Pas un nouvel agent : une
oreille, une voix et un HUD pour ceux qui sont déjà là.

[![Python](https://img.shields.io/badge/python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org)
[![Licence MIT](https://img.shields.io/badge/licence-MIT-black)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-291%20passed-2ea043)](tests/)
[![mypy strict](https://img.shields.io/badge/mypy-strict-1f6feb)](pyproject.toml)
[![Phase](https://img.shields.io/badge/phase-5%2F6-f0883e)](docs/ROADMAP.md)

[Démo](#démo) · [Démarrer](#démarrer) · [Providers supportés](#providers-supportés) ·
[Architecture](#architecture) · [Documentation](docs/ARCHITECTURE.md) ·
[Issues](https://github.com/Tiavina-Andriamamivony/jarvis/issues)

[🇬🇧 Read in English](README.md)

</div>

---

## Pourquoi Jarvis ?

Vous avez déjà un agent qui code très bien. Ce que vous n'avez pas, c'est la
possibilité de lui parler pendant que vous regardez ailleurs — un écran, un
tableau, un collègue. Chaque agent réinvente son interface, aucun ne partage la
vôtre, et aucun n'écoute.

Jarvis ne remplace rien. Il se place **devant** votre agent, sans jamais se
mettre entre lui et votre code.

Contrôlez votre agent de code pendant que vous :

- Regardez votre application
- Lisez de la documentation
- Relisez les logs
- Gardez les mains sur le clavier

## Fonctionnalités

- **Entrée vocale** — le VAD local décide quand une phrase se termine ; le
  silence envoie. Aucun bouton, aucun Entrée.
- **Réponses parlées** — synthèse vocale en streaming, coupée instantanément par
  le barge-in.
- **Multi-agents** — une seule interface pour Claude Code, OpenCode, Gemini CLI et
  Codex CLI, selon ce qui est installé sur votre machine.
- **`jarvis send`** — un flux de travail en texte brut, sans voix ni TUI.
- **Frontière de confiance** — panneau de permissions (ACP), fenêtre d'annulation
  avant envoi d'une phrase parlée, mot de confirmation distinct pour le
  destructif.
- **Local d'abord** — capture, VAD, configuration et identifiants restent sur
  votre machine.
- **Extensible** — les adaptateurs tier A (ACP) n'exigent aucune nouvelle ligne de
  code : une entrée de descripteur suffit.

## Démo

![Démo Jarvis](./assets/demo.gif)

*Un tour réel avec Claude Code arrive bientôt. En attendant, voici le HUD en deux
colonnes :*

```
┌───────────────────────┬────────────────────────────────┐
│  VOIX                 │  PROVIDER                      │
│                       │                                │
│  🎤 Listening         │  Claude Code · thinking        │
│  ▁▂▄▆█▆▄▂▁            │                                │
│                       │  ⏺ Read  src/api/routes.py     │
│  « Crée un endpoint   │  ⏺ Edit  src/api/routes.py     │
│    POST /users »      │                                │
│                       │  + @app.post("/users")         │
│  transcript live      │  + async def create_user(...   │
└───────────────────────┴────────────────────────────────┘
  ^C quitter   f2 mute   ^P provider   f3 micro   ^L clear
```

## Démarrer

**Prérequis** — Python 3.11+, `libportaudio` (Arch : `pacman -S portaudio`), et au
moins un agent de code installé.

```bash
uv tool install "jarvis-cli[voice,ui]"   # ou : pipx install "jarvis-cli[voice,ui]"
jarvis setup                             # clé, voix, provider par défaut
jarvis doctor                            # vérifie binaires, audio, clés
```

Les deux extras sont séparés exprès : `voice` tire PortAudio et les WebSockets,
`ui` tire Textual. Sans `ui`, tout reste pilotable en ligne de commande
(`jarvis send`) ; sans `voice`, le HUD marche au clavier.

`jarvis setup` pose trois questions, toutes sautables. La clé ElevenLabs va dans
`~/.config/jarvis/credentials` en `0600` — **jamais** dans `config.toml`, qui
finit dans un dépôt de dotfiles. L'environnement reste prioritaire :

```bash
export ELEVENLABS_API_KEY=sk_...    # l'emporte sur le fichier
```

Sans clé, tout fonctionne encore : le vocal se dégrade, le pilotage reste entier.

### Un tour en texte brut

```bash
jarvis send -p claude "Explique l'erreur de cette traceback"
```

## Providers supportés

Aucun de ces agents ne partage un contrat commun. Ce n'est pas une supposition :
chaque binaire a été exécuté et son protocole relevé
([PROVIDERS.md](docs/PROVIDERS.md)).

| Provider | Protocole | Tier | Streaming | Session | Permissions | Statut |
|---|---|:--:|:--:|:--:|:--:|---|
| **Claude Code** | `stream-json` bidirectionnel | B | ✅ token | ✅ | — | ✅ Testé |
| **OpenCode** | ACP · JSON-RPC 2.0 / stdio | A | ✅ token | ✅ | ✅ | ✅ Testé |
| **Gemini CLI** | ACP · JSON-RPC 2.0 / stdio | A | ✅ token | ✅ | ✅ | ⚠️ Dépend du compte |
| **Codex CLI** | `exec --json`, 1 tour / process | B | ✅ event | `thread_id` | — | ⚠️ Dépend du compte |
| **Bonsai** | aucun mode headless — PTY | C | brut | ✅ | — | 🔜 Phase 5 |

**Tier A est le chemin d'extension.** Ajouter un agent ACP (Zed, JetBrains,
Kiro…) ne demande aucune ligne de logique : une entrée de descripteur suffit.
L'adaptateur existe déjà.

Gemini CLI et Codex CLI sont pilotés correctement mais refusés en amont par leur
compte sur la machine de référence. Leurs messages sont relayés tels quels, sans
être maquillés en bug.

## Commandes

| Commande | Rôle |
|---|---|
| `jarvis` | menu de sélection, puis session complète |
| `jarvis start --no-voice` | le HUD au clavier seul, sans toucher au micro |
| `jarvis setup` | clé API, voix, provider par défaut, en une passe |
| `jarvis providers` | ce qui est installé, avec tier et capacités mesurées |
| `jarvis send -p claude "..."` | un tour, en texte brut, sans voix ni TUI |
| `jarvis listen` | vumètre et transcripts live, sans provider |
| `jarvis say "..."` | vocalise une ligne, vérifie la sortie audio |
| `jarvis voices` | liste les voix disponibles pour votre clé, et en choisit une |
| `jarvis doctor` | diagnostic : binaires, PortAudio, clés, Python |
| `jarvis config` | configuration effective après toutes les précédences |

### Configuration

`~/.config/jarvis/config.toml`, entièrement optionnel :

```toml
provider = "claude"
tts      = true
voice    = "EXAVITQu4vr4xnSDxMaL"   # un *id*, pas un nom : `jarvis voices`
theme    = "iron"

[vad]
silence_ms = 700        # silence avant envoi automatique

[providers.claude]
args = ["--model", "opus"]
```

Précédence : défauts < fichier < environnement (`JARVIS_*`) < options CLI.

## Confidentialité et sécurité

Un outil qui écoute votre micro et envoie des commandes à un agent de code vous
doit une réponse précise. La voici :

**Reste sur votre machine**
- La capture et la détection d'activité vocale (VAD) sont locales — l'audio ne
  part jamais avant que vous ayez fini de parler.
- La configuration et la clé API ElevenLabs
  (`~/.config/jarvis/credentials`, `0600`).
- Le bus d'événements est en processus. Aucune télémétrie, aucun compte, aucun
  cloud.

**Quitte votre machine**
- La reconnaissance et la synthèse vocales passent par un WebSocket vers
  **ElevenLabs** — uniquement pendant que vous parlez, ou que Jarvis vous parle.
- Les invites vont à l'agent de code que vous avez choisi, sous la politique de
  données de cet agent (Claude Code, OpenCode, …).

**La frontière de confiance**
- Jarvis ne répond **jamais** à une demande de permission à votre place
  ([ADR-0007](docs/adr/0007-voice-trust-boundary.md)).
- Un ordre destructeur exige un mot de confirmation distinct, et une phrase
  parlée patiente dans une fenêtre d'annulation avant d'être envoyée.

## Architecture

```
        voix                 cœur                    providers
   ┌───────────┐      ┌────────────────┐      ┌──────────────────┐
   │  capture  │      │                │      │  tier A · ACP    │
   │    VAD    │─────▶│   event bus    │◀────▶│  tier B · JSONL  │
   │  STT/TTS  │      │    (typé)      │      │  tier C · PTY    │
   └───────────┘      └────────┬───────┘      └──────────────────┘
                               │
                     ┌─────────┴────────┐
                     │   TUI · plugins  │
                     └──────────────────┘
```

Une seule règle structurelle : **tout passe par le bus.** Aucun sous-système
n'en appelle un autre. L'UI ne touche jamais un provider, la voix ne touche jamais
l'UI, un plugin ne touche ni l'un ni l'autre. Chaque événement est **typé** — un
nom d'événement mal orthographié est une erreur de type, pas un abonnement
silencieusement mort.

### Ce qui a été décidé, et pourquoi

- **Python seul, pas d'hybride Node.** Toutes les frontières provider sont déjà du
  JSON sur stdio ; un pont Node n'ajouterait aucune capacité, seulement un runtime
  à superviser. [ADR-0001](docs/adr/0001-language-and-runtime.md)
- **VAD local, malgré le VAD serveur d'ElevenLabs.** Ne pas téléverser le silence
  d'une pièce toute la journée, alimenter le vumètre à la milliseconde, couper le
  barge-in instantanément. Trois raisons qu'un aller-retour réseau ne peut pas
  couvrir. [ADR-0003](docs/adr/0003-voice-pipeline.md)
- **Files bornées par abonné.** Un plugin lent remplit sa propre file et gèle
  personne. Les événements cosmétiques sont marqués perdables ; un delta de texte
  ne l'est jamais. [ADR-0005](docs/adr/0005-event-bus.md)
- **La voix est une frontière de confiance.** Un micro ouvert relié à un agent qui
  écrit sur le disque. Jarvis ne répond jamais à une demande de permission à votre
  place. [ADR-0007](docs/adr/0007-voice-trust-boundary.md)

## Roadmap

| Phase | Contenu | État |
|---|---|:--:|
| 0–4 | conception, ADR, bus, adaptateurs, vocal, TUI | ✅ |
| 5 | frontière de confiance : permissions, annulation, ducking, tier C | ◐ en cours |
| 6 | plugins, packaging (PKGBUILD Arch, PyPI), CI | ◻ |

Le panneau de permissions et la fenêtre d'annulation sont livrés. Validé de bout
en bout sur la machine de référence : OpenCode et Claude Code répondent via
`jarvis send`.

## Contribuer

```bash
git clone https://github.com/Tiavina-Andriamamivony/jarvis.git && cd jarvis
uv sync --extra voice --extra ui

uv run pytest                 # 294 tests, aucun réseau
uv run pytest -m integration  # contre les vrais binaires installés
uv run ruff check src tests
uv run mypy src tests         # strict
```

Voir [CONTRIBUTING.md](CONTRIBUTING.md) pour les conventions. Les tests pilotent
de **faux agents qui parlent les vrais protocoles**, capturés depuis les binaires
installés — pas des mocks des hypothèses de l'adaptateur.

## Documentation

| Document | Contenu |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | schéma, flux d'un tour de parole, responsabilités |
| [PROVIDERS.md](docs/PROVIDERS.md) | matrice de capacités mesurée, tiers, extension |
| [ROADMAP.md](docs/ROADMAP.md) | phases, tests et démonstration de chacune |
| [TREE.md](docs/TREE.md) | arborescence cible, fichier par phase |
| [adr/](docs/adr/) | les sept décisions et leurs compromis assumés |

## Plateformes

Arch Linux / CachyOS en priorité, puis Ubuntu, Fedora, macOS. Windows hors
périmètre v1 : PTY et audio y divergent trop pour tenir la même promesse.

## Licence

[MIT](LICENSE)
