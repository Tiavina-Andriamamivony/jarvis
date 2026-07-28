# Jarvis CLI

Surcouche vocale universelle pour les agents IA en ligne de commande déjà
installés sur votre machine.

Jarvis n'est **pas** un agent. Il ne remplace ni Claude Code, ni Codex, ni Gemini
CLI : il leur ajoute une oreille, une voix et un HUD. Vous parlez, l'agent
travaille, Jarvis affiche et vocalise. Le provider reste maître de bout en bout.

```
+-----------------------+------------------------------+
|  VOIX                 |  PROVIDER                    |
|                       |                              |
|  🎤 Listening         |  Claude Code                 |
|  ▁▂▄▆█▆▄▂▁            |  Thinking...                 |
|                       |                              |
|  « Crée un endpoint » |  génération live             |
|  transcript live      |  tool calls · diff · logs    |
+-----------------------+------------------------------+
```

## État

**Phase 0 — conception.** Les décisions d'architecture sont écrites et la matrice
de capacités des providers a été mesurée sur de vrais binaires. Aucun code métier
n'est encore livré : c'est délibéré, la conception attend validation.

## Documentation

| Document | Contenu |
|---|---|
| [ARCHITECTURE.md](docs/ARCHITECTURE.md) | schéma, flux d'un tour de parole, responsabilités |
| [PROVIDERS.md](docs/PROVIDERS.md) | matrice de capacités **mesurée**, tiers, extension |
| [ROADMAP.md](docs/ROADMAP.md) | phases, tests, démonstration de chacune |
| [TREE.md](docs/TREE.md) | arborescence cible, fichier par phase |
| [adr/](docs/adr/) | décisions et compromis assumés |

## Le résultat de conception le plus important

Les providers **ne partagent pas un contrat commun**. Vérifié en exécutant chaque
binaire :

| Provider | Mécanisme | Tier |
|---|---|---|
| Gemini CLI 0.44.0 | ACP — JSON-RPC 2.0 / stdio | A |
| OpenCode 1.18.5 | ACP — JSON-RPC 2.0 / stdio | A |
| Claude Code | `stream-json` bidirectionnel | B |
| Codex CLI | `exec --json`, un tour par process | B |
| Bonsai | aucun mode headless — PTY only | C |

D'où l'architecture retenue : **une interface `Provider`, trois adaptateurs de
tier**. Ajouter un agent ACP (Zed, JetBrains, Kiro…) ne demandera aucune ligne de
logique — seulement une entrée de descripteur.

## Décisions clés

- **Python seul, pas d'hybride Node** — toutes les frontières provider sont déjà
  du JSON sur stdio, donc un pont Node n'apporterait aucune capacité
  ([ADR-0001](docs/adr/0001-language-and-runtime.md)).
- **VAD local malgré le VAD serveur d'ElevenLabs** — ne pas téléverser le
  silence, vumètre réactif, coupure de barge-in instantanée
  ([ADR-0003](docs/adr/0003-voice-pipeline.md)).
- **La voix est une frontière de confiance** — un micro ouvert relié à un agent qui
  écrit sur le disque. Jarvis ne contourne jamais les permissions d'un provider
  ([ADR-0007](docs/adr/0007-voice-trust-boundary.md)).

## Plateformes

Arch Linux / CachyOS en priorité, puis Ubuntu, Fedora, macOS. Windows hors
périmètre v1 (PTY et audio divergent trop).

## Licence

MIT
