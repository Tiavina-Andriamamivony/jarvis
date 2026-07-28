# ADR-0005 — Event bus : asyncio en-process, typé

- **Statut** : accepté
- **Date** : 2026-07-28

## Contexte

Quatre sous-systèmes doivent se coordonner sans se connaître : vocal, providers,
UI, plugins. La spécification demande un event bus et une architecture découplée.

## Décision

Un bus **en-process, asyncio, avec des événements typés en `dataclass`** et une
distribution par abonnement. Pas de broker, pas de réseau, pas de sérialisation.

Les événements sont des classes, pas des chaînes ni des dictionnaires :
`VoiceText(text=..., is_final=True)`, `ProviderOutput(...)`. La correspondance se
fait sur le type, ce que `mypy` vérifie — une faute de frappe dans un nom
d'événement devient une erreur de compilation plutôt qu'un abonnement
silencieusement mort.

Le vocabulaire suit la spécification : `SESSION_START`, `SESSION_END`,
`VOICE_START`, `VOICE_STOP`, `VOICE_TEXT`, `COMMAND_SENT`, `PROVIDER_OUTPUT`,
`PROVIDER_ERROR`, `TTS_START`, `TTS_END`, étendu de ce que les mesures ont révélé
comme nécessaire : `TOOL_CALL`, `PERMISSION_REQUEST` (ACP), `PROVIDER_STATE`.

## Deux règles qui évitent les pannes classiques

**Un abonné lent ne bloque pas le bus.** Chaque abonné a sa propre file bornée. À
saturation, on jette les événements de haute fréquence (`AudioLevel`, deltas de
texte) et on préserve les événements de cycle de vie. Sans cela, un plugin lent
gèlerait le rendu de la TUI — la panne la plus prévisible de cette architecture.

**Une exception d'abonné est journalisée, pas propagée.** Un plugin tiers qui
lève ne doit pas tuer la session vocale.

## Conséquences

- Les plugins n'obtiennent qu'un accès au bus : ils observent et publient, ils ne
  peuvent pas atteindre les internes. Voir ADR-0006.
- Les tests remplacent n'importe quel sous-système par un abonné qui enregistre
  les événements ; presque tout devient testable sans audio ni subprocess.
- Un événement perdu sous charge est un compromis explicite : la fluidité de
  l'interface primer sur l'exhaustivité de la télémétrie.
- Coût accepté : pas de persistance ni de rejeu inter-process. Non requis — la
  session est locale et éphémère.
