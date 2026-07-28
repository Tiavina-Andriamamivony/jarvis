# ADR-0001 — Langage et runtime : Python seul, pas d'hybride

- **Statut** : accepté
- **Date** : 2026-07-28
- **Décideurs** : mainteneurs Jarvis CLI

## Contexte

Jarvis doit simultanément : capturer l'audio du micro, tenir deux WebSockets
(STT et TTS), superviser un subprocess (parfois un PTY), et redessiner une TUI —
tout en restant fluide. La question posée était Python, JavaScript, ou une
architecture hybride « Python pour l'audio, Node pour certains providers ».

## Décision

**Python 3.11+ exclusivement.** Pas de composant Node dans le runtime.

## Justification

L'argument décisif est venu des mesures de `docs/PROVIDERS.md` : **tous les
providers pilotables communiquent en JSON sur stdio.** ACP est du JSON-RPC 2.0
NDJSON ; Claude et Codex émettent du JSONL. Aucun ne demande de charger un module
JavaScript en mémoire.

Autrement dit, la frontière avec les providers est déjà un protocole texte
inter-langage. Un pont Node n'apporterait rien : il ajouterait un runtime, un
gestionnaire de paquets, une étape de build et une frontière IPC de plus pour
produire exactement les mêmes octets que `asyncio.create_subprocess_exec`. C'est
la dépendance à ne pas prendre.

Le reste penche du même côté :

- **Audio** — `libportaudio.so.2` est déjà présent sur la machine cible, et
  PipeWire expose une couche de compatibilité Pulse (`Server Protocol Version:
  35`, vérifié). `sounddevice` + `numpy` donnent des blocs PCM directement
  exploitables. En Node, l'audio natif implique une compilation node-gyp, le
  point de fragilité classique en packaging Linux.
- **TUI** — Textual est plus mûr que Ink pour du multi-panneaux à haute fréquence
  de rafraîchissement (voir ADR-0004).
- **Concurrence** — un seul `asyncio` orchestre audio, WebSockets, subprocess et
  rendu. Textual *est* une application asyncio : pas de boucle d'événements
  concurrente à réconcilier.
- **Écosystème** — `pydantic` pour le typage aux frontières, `httpx`/`websockets`
  pour le réseau, `pytest`/`pytest-asyncio` pour les tests, `uv` pour un
  environnement reproductible et une installation en outil isolé.

## Conséquences

- Un seul runtime à installer, un seul `pyproject.toml`, `uv tool install jarvis`
  comme chemin de distribution.
- Les providers écrits en Node (Gemini, OpenCode, Claude, Bonsai) restent des
  binaires opaques lancés en subprocess — c'est le but : Jarvis pilote, il
  n'importe pas.
- Coût accepté : Python démarre plus lentement qu'un binaire natif. Non
  pertinent, la latence perçue est dominée par le réseau STT/TTS (~150 ms) et par
  le temps de réflexion de l'agent.
- Si un jour un provider n'expose *que* une API JS en-process, il sera enveloppé
  dans un petit sidecar stdio plutôt que d'hybrider le cœur.

## Alternatives écartées

- **Node/TypeScript seul** — Ink convient à des UI simples, pas à du streaming
  dense multi-panneaux ; l'audio natif est un risque de packaging.
- **Hybride Python + Node** — deux runtimes, deux gestionnaires de paquets, une
  IPC supplémentaire, pour zéro capacité gagnée. Rejeté explicitement.
- **Rust** — meilleur runtime, mais coûte la vélocité et la contribution externe
  sur un projet dont la valeur est l'intégration, pas la performance brute.
