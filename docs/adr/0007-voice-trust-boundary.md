# ADR-0007 — La voix est une frontière de confiance

- **Statut** : accepté
- **Date** : 2026-07-28

## Contexte

Cet ADR n'était pas demandé. Il existe parce que la conception a fait apparaître un
risque que le reste de l'architecture rendrait invisible.

Jarvis relie un micro toujours ouvert à des agents capables d'écrire des fichiers,
lancer des commandes et faire des commits. Trois faits, chacun bénin, se combinent
mal :

1. Le VAD envoie automatiquement au silence — **aucune confirmation humaine** entre
   la parole et l'exécution.
2. Un transcript est une **supposition d'un modèle** sur du bruit ambiant : une
   conversation à côté, une visio, une vidéo qui joue, un collègue de passage.
3. Certains providers acceptent des modes d'auto-approbation
   (`--yolo`, `--auto`, `--dangerously-skip-permissions`).

Combinés : une phrase prononcée dans une pièce peut devenir une action irréversible
sur le disque. Et le TTS, qui vocalise la sortie de l'agent, ferme une boucle
audio — un haut-parleur peut réalimenter le micro.

## Décision

**Jarvis ne contourne jamais les permissions d'un provider, et n'active aucun mode
d'auto-approbation.**

Concrètement :

- Aucun flag d'auto-approbation n'est ajouté par Jarvis. Si l'utilisateur en veut,
  il le met dans sa configuration en le sachant ; ce n'est pas un défaut, et l'UI
  affiche un indicateur visible quand un tel mode est actif.
- `session/request_permission` (ACP) devient un **panneau de confirmation
  explicite**. C'est un gain net du tier A : le point de décision est structuré.
- Une confirmation vocale d'une action destructrice exige un mot de confirmation
  distinct, pas un simple « oui » — trop facilement produit par un faux positif de
  transcription.
- **Le TTS se met en pause quand le micro est armé** en configuration
  haut-parleurs. Cela évite la boucle audio et le coût de transcrire sa propre
  voix. Le port du casque est recommandé et documenté.
- `Ctrl+S` (micro suspendu) doit être **fiable et visible d'un coup d'œil** : c'est
  le coupe-circuit. L'état du micro est le premier élément du panneau gauche.
- Le transcript envoyé est **affiché avant l'envoi**, et un délai d'annulation
  court permet de rattraper une phrase mal captée.

### Providers qui exfiltrent des données

Bonsai avertit qu'il téléverse le répertoire de travail pour de l'entraînement
(voir `docs/PROVIDERS.md`). Jarvis **relaie cet avertissement avant de lancer la
session** et ne répond jamais automatiquement à cette invite. Piloter un provider
ne veut pas dire consentir à sa place.

Règle générale : quand un provider pose une question sur la confidentialité ou une
autorisation, Jarvis fait remonter la question à l'humain. Le rôle de Jarvis est
la transcription et l'affichage, pas le consentement.

### Entrée non fiable pour les plugins

Les plugins ne doivent jamais déclencher d'action sur `VOICE_TEXT`. Le chemin
correct est `COMMAND_SENT` — après validation humaine. Documenté dans le contrat
de plugin.

## Conséquences

- Quelques frictions volontaires sur un produit dont l'argument est la fluidité.
  C'est le bon compromis : le mode mains libres est confortable jusqu'au premier
  `rm` déclenché par une conversation de couloir.
- Coût accepté : Jarvis ne sera pas « plus rapide » que l'agent sous-jacent en
  matière d'approbations. Ce n'est pas son travail.
- Cela renforce l'architecture : Jarvis reste une **interface**, jamais une
  autorité. Le provider demeure maître, comme la spécification l'exige.
