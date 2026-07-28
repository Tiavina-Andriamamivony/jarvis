# ADR-0002 — Tiers de providers : une interface, trois adaptateurs

- **Statut** : accepté
- **Date** : 2026-07-28

## Contexte

La spécification demandait une interface commune :

```
Provider: start() stop() sendPrompt() stream() cancel() status()
```

Les mesures de `docs/PROVIDERS.md` invalident l'hypothèse implicite selon
laquelle ces six méthodes s'implémenteraient de la même façon partout :

- Gemini et OpenCode parlent **ACP** (JSON-RPC 2.0/stdio) — session persistante,
  annulation propre, permissions structurées.
- Claude parle un **stream-json bidirectionnel** — session persistante aussi,
  mais schéma d'événements propriétaire.
- Codex parle **JSONL en un tour par process** — `sendPrompt()` doit *relancer* un
  process et réinjecter un `thread_id`.
- Bonsai ne parle **rien** — aucun mode headless, uniquement un TUI interactif.

`stream()` sur un flux `text_delta`, sur un `session/update` ACP et sur du
scraping ANSI ne sont pas la même opération. Forcer une seule implémentation
produirait exactement la logique spaghetti que le projet veut éviter.

## Décision

Garder **une seule interface** (`Provider`, protocole abstrait) et l'implémenter
par **trois adaptateurs** correspondant aux trois tiers réels. Chaque provider
concret est alors soit une simple donnée de configuration, soit une petite
sous-classe.

```
                     ┌──────────────────────────┐
                     │   Provider (Protocol)    │
                     │  start/stop/send/stream  │
                     │  cancel/status/caps      │
                     └────────────┬─────────────┘
              ┌───────────────────┼───────────────────┐
       ┌──────┴──────┐     ┌──────┴──────┐     ┌──────┴──────┐
       │ AcpAdapter  │     │ JsonlAdapter│     │ PtyAdapter  │
       │  (tier A)   │     │  (tier B)   │     │  (tier C)   │
       └──────┬──────┘     └──────┬──────┘     └──────┬──────┘
              │                   │                   │
      gemini, opencode      claude, codex           bonsai
      (+ tout agent ACP)   (1 mapping/provider)   (dégradé)
```

Le modèle d'événements interne (`core/events.py`) **copie la sémantique ACP** :
ACP est un standard ouvert, multi-éditeurs, gouverné par une communauté, et c'est
le tier le plus riche. Les tiers B et C sont donc traduits *vers* ACP, jamais
l'inverse. Un provider Tier A traverse Jarvis presque sans transformation.

## Négociation de capacités

Aucun code ne suppose une capacité. Chaque adaptateur publie un
`ProviderCapabilities` (`token_streaming`, `persistent_session`,
`structured_tool_calls`, `structured_diff`, `permission_prompts`,
`cancellation`), et l'UI s'adapte : un provider sans `structured_diff` n'affiche
pas de panneau de diff vide, il affiche du texte brut. C'est le mécanisme
d'honnêteté de l'interface — le tier C est visiblement étiqueté comme dégradé.

## Conséquences

- **Ajouter un agent ACP = une entrée de descripteur, zéro ligne de logique.**
  C'est le chemin d'extension privilégié et il couvre la direction de l'industrie
  (Zed, JetBrains, Kiro, Gemini).
- Ajouter un provider tier B = une sous-classe + une table de correspondance
  d'événements. Borné, testable avec des fixtures JSONL enregistrées.
- Le cœur ne connaît aucun nom de provider. La détection produit des
  descripteurs ; le `manager` ne voit que l'interface.
- Coût accepté : trois chemins de code au lieu d'un. C'est le reflet fidèle de la
  réalité mesurée, pas une abstraction spéculative — chaque tier existe parce
  qu'un provider installé l'exige.
- Le tier C reste volontairement pauvre. Aucun effort ne sera investi pour en
  extraire des tool calls fiables par scraping ANSI.

## Alternatives écartées

- **Un adaptateur unique paramétré** — aurait fusionné trois cycles de vie
  incompatibles (stdin maintenu vs un process par tour vs PTY) dans une cascade
  de conditions.
- **Tier A uniquement** — architecturalement le plus propre, mais exclurait
  Claude Code, qui est le provider principal de l'utilisateur. Inacceptable.
- **Écrire un pont ACP pour chaque provider non-ACP** — élégant, mais c'est
  maintenir cinq projets au lieu d'un.
