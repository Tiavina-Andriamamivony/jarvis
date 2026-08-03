<div align="center">

# Jarvis CLI

**Parlez à l'agent IA que vous utilisez déjà.**

Une surcouche vocale universelle pour Claude Code, Codex, OpenCode, Gemini CLI et
les suivants. Pas un nouvel agent — une oreille, une voix et un HUD pour ceux qui
sont déjà installés sur votre machine.

[![Python](https://img.shields.io/badge/python-3.11+-3776AB?logo=python&logoColor=white)](https://www.python.org)
[![Licence MIT](https://img.shields.io/badge/licence-MIT-black)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-220%20passed-2ea043)](tests/)
[![mypy strict](https://img.shields.io/badge/mypy-strict-1f6feb)](pyproject.toml)
[![Phase](https://img.shields.io/badge/phase-4%2F6-f0883e)](docs/ROADMAP.md)

[Démarrer](#démarrer) · [Comment ça marche](#comment-ça-marche) ·
[Providers](#providers-supportés) · [Architecture](#architecture) ·
[Roadmap](docs/ROADMAP.md)

</div>

---

## Le problème

Vous avez déjà un agent qui code très bien. Ce que vous n'avez pas, c'est la
possibilité de lui parler pendant que vous regardez ailleurs — un écran, un
tableau, un collègue. Chaque agent réinvente son interface, aucun ne partage la
vôtre, et aucun n'écoute.

Jarvis ne remplace rien. Il se place **devant** votre agent, sans jamais se mettre
entre lui et votre code.

```
                                       ┌──────────────────┐
     🎤  ──▶  VAD local  ──▶  STT  ──▶ │   VOTRE AGENT    │
                                       │  (inchangé)      │
     🔊  ◀──  TTS       ◀──  texte ◀── └──────────────────┘
```

## Comment ça marche

Depuis n'importe quel dossier :

```bash
jarvis
```

```
Providers détectés

  [1] Gemini CLI     tier A  ACP              stream, session, tools, diff, perms, cancel
  [2] OpenCode       tier A  ACP              stream, session, tools, diff, perms, cancel
  [3] Claude Code    tier B  JSON stream      stream, session, tools, cancel
  [4] Codex CLI      tier B  JSON stream      stream, tools, cancel
  [5] Bonsai         tier C  PTY (dégradé)    session

Choisir :
```

Jarvis lance le provider dans le dossier courant, puis ouvre un HUD en deux
colonnes. Vous parlez. Le silence envoie. Aucun bouton, aucun Entrée.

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

## Providers supportés

Aucun de ces agents ne partage un contrat commun. Ce n'est pas une supposition :
chaque binaire a été exécuté et son protocole relevé
([PROVIDERS.md](docs/PROVIDERS.md)).

| Provider | Protocole | Tier | Streaming | Session | Permissions |
|---|---|:--:|:--:|:--:|:--:|
| **Gemini CLI** | ACP · JSON-RPC 2.0 / stdio | A | ✅ token | ✅ | ✅ |
| **OpenCode** | ACP · JSON-RPC 2.0 / stdio | A | ✅ token | ✅ | ✅ |
| **Claude Code** | `stream-json` bidirectionnel | B | ✅ token | ✅ | — |
| **Codex CLI** | `exec --json`, 1 tour / process | B | ✅ event | `thread_id` | — |
| **Bonsai** | aucun mode headless — PTY | C | brut | ✅ | — |

**Tier A est le chemin d'extension.** Ajouter un agent ACP (Zed, JetBrains, Kiro…)
ne demande aucune ligne de logique : une entrée de descripteur suffit. L'adaptateur
existe déjà.

## Démarrer

**Prérequis** : Python 3.11+, `libportaudio` (Arch : `pacman -S portaudio`), et au
moins un agent installé.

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

### Commandes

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
                     │   TUI  ·  plugins │
                     └──────────────────┘
```

Aucun sous-système n'en appelle un autre. L'UI ne touche jamais un provider, la
voix ne touche jamais l'UI, un plugin ne touche ni l'un ni l'autre. Tout passe par
un bus d'événements **typés** — un nom d'événement mal orthographié est une erreur
de type, pas un abonnement silencieusement mort.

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
  place, et un ordre destructeur exige un mot de confirmation distinct.
  [ADR-0007](docs/adr/0007-voice-trust-boundary.md)

## État du projet

| Phase | Contenu | État |
|---|---|:--:|
| 0 | conception, ADR, capacités mesurées | ✅ |
| 1 | config, event bus, détection des providers | ✅ |
| 2 | adaptateurs tier A et B, `jarvis send` | ✅ |
| 3 | VAD, STT streaming, TTS streaming | ✅ |
| 4 | TUI Textual, thème `iron`, raccourcis | ✅ |
| 5 | permissions, fenêtre d'annulation, tier C | ◻ |
| 6 | plugins, packaging Arch, PyPI | ◻ |

Validé sur la machine de référence : OpenCode et Claude Code répondent de bout en
bout via `jarvis send`. Gemini CLI et Codex CLI sont pilotés correctement mais
refusés en amont par leur compte — les deux messages sont relayés tels quels, sans
être maquillés en bug.

## Développement

```bash
git clone https://github.com/<vous>/jarvis && cd jarvis
uv sync --extra voice --extra ui

uv run pytest                 # 220 tests, aucun réseau
uv run pytest -m integration  # contre les vrais binaires installés
uv run ruff check src tests
uv run mypy src tests         # strict
```

Sans les extras, les tests vocaux et TUI se `skip` au lieu d'échouer — l'import
est conditionnel, donc la suite reste verte sur une machine sans PortAudio.

Les tests pilotent de **faux agents qui parlent les vrais protocoles**, capturés
depuis les binaires installés — pas des mocks des hypothèses de l'adaptateur. Les
tests d'intégration ont immédiatement payé leur écriture : `codex exec` attend
l'EOF de stdin avant de démarrer son tour, ce qui figeait chaque tour réel pendant
que toute la suite sur agents factices restait verte.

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

MIT
