# Matrice de capacités des providers

Ce document est **empirique**. Chaque ligne a été vérifiée en exécutant le binaire
réellement installé, pas en lisant la documentation. C'est la base factuelle de
l'ADR-0002 (tiers de providers).

Environnement de mesure : CachyOS (Arch), Python 3.12.0, Node 24.18.0, 2026-07-28.

## Résumé

| Provider | Version | Tier | Mécanisme | Streaming token | Session persistante | Annulation | Permissions structurées |
|---|---|---|---|---|---|---|---|
| Gemini CLI | 0.44.0 | **A** | ACP (JSON-RPC 2.0 / stdio) | oui | oui | `session/cancel` | oui |
| OpenCode | 1.18.5 | **A** | ACP (JSON-RPC 2.0 / stdio) | oui | oui | `session/cancel` | oui |
| Claude Code | — | **B** | `stream-json` bidirectionnel | oui (`text_delta`) | oui (stdin ouvert) | fermeture stdin / SIGINT | non (flags CLI) |
| Codex CLI | — | **B** | `exec --json` (JSONL) | par événement | non (1 turn / process) | SIGINT | non (sandbox policy) |
| Bonsai | — | **C** | PTY interactif uniquement | via scraping | oui (process vivant) | SIGINT | non |

## Tier A — ACP (Agent Client Protocol)

Protocole ouvert (Zed Industries), JSON-RPC 2.0 en NDJSON sur stdin/stdout, même
transport que LSP. C'est la **cible de normalisation** de Jarvis : le modèle de
données interne copie la sémantique ACP, et les tiers B/C sont adaptés *vers* elle.

Handshake vérifié :

```console
$ printf '%s\n' '{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":1,
  "clientCapabilities":{"fs":{"readTextFile":true,"writeTextFile":true}}}}' | gemini --acp
{"jsonrpc":"2.0","id":0,"result":{"protocolVersion":1,"authMethods":[...],
 "agentInfo":{"name":"gemini-cli","title":"Gemini CLI","version":"0.44.0"},
 "agentCapabilities":{"loadSession":true,
   "promptCapabilities":{"image":true,"audio":true,"embeddedContext":true},
   "mcpCapabilities":{"http":true,"sse":true}}}}
```

```console
$ ... | opencode acp
{"jsonrpc":"2.0","id":0,"result":{"protocolVersion":1,"agentCapabilities":{
  "loadSession":true,"mcpCapabilities":{"http":true,"sse":true},
  "promptCapabilities":{"embeddedContext":true,"image":true},
  "sessionCapabilities":{"close":{},"fork":{},"list":{},"resume":{}}},
  "agentInfo":{"name":"OpenCode","version":"1.18.5"}}}
```

Méthodes garanties par la spec : `initialize`, `session/new`, `session/prompt`,
`session/cancel`, notification `session/update`. Callbacks agent → client :
`fs/read_text_file`, `fs/write_text_file`, `session/request_permission`.

Conséquences pour Jarvis :

- **Un seul adaptateur** couvre Gemini et OpenCode (et tout futur agent ACP :
  Kiro, JetBrains, Hermes…). C'est le chemin d'extension par défaut.
- `session/request_permission` donne un vrai dialogue de permission → panneau de
  confirmation dans la TUI, confirmable à la voix. Voir ADR-0007.
- `promptCapabilities.audio` de Gemini est noté mais **non utilisé** : Jarvis
  transcrit localement pour afficher le transcript et rester provider-agnostique.
- Ne jamais déduire la compatibilité du numéro de version : utiliser le
  `protocolVersion` négocié et les `agentCapabilities` échangées.

## Tier B — Flux JSON propriétaire

### Claude Code

Le plus riche des tiers B : stdin **reste ouvert**, donc session persistante et
multi-tours dans un seul process, comme le tier A.

```console
$ printf '%s\n' '{"type":"user","message":{"role":"user","content":[
    {"type":"text","text":"Reply with exactly the word PONG and nothing else."}]}}' \
  | claude -p --bare --input-format stream-json --output-format stream-json \
      --include-partial-messages --verbose
```

Types d'événements observés (comptés sur un tour minimal) :

```
7 stream_event      2 text_delta        2 text          2 system
2 message           2 content_block_delta   1 result    1 message_stop
1 message_start     1 message_delta     1 content_block_stop
1 content_block_start   1 assistant
```

Le vrai streaming token-par-token vit dans
`stream_event → content_block_delta → text_delta`. `--include-partial-messages`
est obligatoire pour l'obtenir, et n'est valide qu'avec `--print` +
`--output-format stream-json`. `--replay-user-messages` sert d'accusé de
réception pour synchroniser l'UI.

`--bare` est utilisé pour les probes : il désactive hooks, LSP, plugins et
auto-discovery CLAUDE.md. Sans lui, les hooks de session polluent le flux
d'événements (vérifié : les `hook_started`/`hook_response` de l'environnement
local occupaient les premiers kilo-octets de sortie).

### Codex CLI

```console
$ codex exec --json --skip-git-repo-check "..."
{"type":"thread.started","thread_id":"019fa9e7-d392-7032-8ed2-e80251face19"}
{"type":"turn.started"}
{"type":"error","message":"..."}
{"type":"turn.failed","error":{"message":"..."}}
```

Différence structurelle : `codex exec` est **un tour par process**. La continuité
passe par `thread_id` (`resume`), pas par un stdin maintenu. L'adaptateur doit
donc relancer un process par tour et réinjecter le thread — le cycle de vie n'est
pas celui de Claude, même si le transport se ressemble.

`--skip-git-repo-check` est nécessaire hors dépôt Git. Un
`codex app-server` / `mcp-server` existe et pourrait offrir une session longue :
piste d'amélioration, non retenue en phase 1 (`[experimental]`).

Note de mesure : le tour a échoué pour une raison d'autorisation de compte
(`The 'gpt-5.3-codex' model is not supported when using Codex with a ChatGPT
account.`), pas de protocole. La forme des événements est confirmée ; le contenu
d'un tour réussi reste à valider — **et le chemin d'erreur observé est justement
celui que la TUI doit savoir afficher**.

## Tier C — PTY

### Bonsai

Aucun mode headless. `bonsai --help` n'expose que `login`, `start`, `logout`, et
`bonsai start` ouvre immédiatement un prompt interactif :

```
┌  🌱 Bonsai Start
◆  Bonsai snapshots and uploads your working directory... Continue?
│  ○ Yes / ● No
```

Recherche de `json|print|headless` dans l'aide : **0 occurrence**.

Deux conséquences non négociables :

1. Piloter Bonsai impose un **pseudo-terminal** (`pty`) et l'envoi de frappes.
   La sortie est de l'ANSI destiné à un humain, donc « parsée » par scraping :
   pas de tool calls fiables, pas de diff structuré.
2. Ce provider **téléverse le répertoire de travail** pour de l'entraînement.
   Jarvis doit afficher cet avertissement avant de lancer la session et ne jamais
   auto-répondre « Yes » à cette question. Voir ADR-0007.

Le tier C est un mode **dégradé et explicitement étiqueté comme tel** dans l'UI.
Il existe pour que « Jarvis marche avec ce que j'ai installé » reste vrai, pas
pour prétendre à la parité.

## Détection

Binaires trouvés sur la machine de référence :

```
claude    /home/yuta/.npm/_npx/0f6b1cbba8acb30b/node_modules/.bin/claude
codex     /usr/bin/codex
opencode  /home/yuta/.opencode/bin/opencode
gemini    /usr/bin/gemini
bonsai    /usr/bin/bonsai
```

Le cas `claude` est instructif : il vit dans un cache `_npx`, donc la détection ne
peut pas se limiter aux préfixes d'installation classiques. `shutil.which` sur le
`PATH` effectif est la source de vérité ; les sondes npm/pipx/cargo/brew/pacman
ne servent qu'à **suggérer** un provider installé mais absent du `PATH`.

## Comment ajouter un provider

1. Identifier son tier avec les commandes ci-dessus (`--help`, puis handshake).
2. Tier A → une entrée de descripteur, zéro code.
3. Tier B → une sous-classe de l'adaptateur JSONL + une table de correspondance
   d'événements.
4. Tier C → dernier recours.
