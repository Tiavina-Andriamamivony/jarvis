# ADR-0004 — TUI : Textual

- **Statut** : accepté
- **Date** : 2026-07-28

## Contexte

Deux panneaux verticaux, streaming caractère par caractère à droite, vumètre
animé à gauche, raccourcis globaux, fond noir sobre. Pas de GUI, pas de
navigateur, pas d'Electron.

## Décision

**Textual** (qui embarque Rich), avec des widgets dédiés dans `ui/widgets/`.

## Justification

- Textual **est** une application asyncio. Le reste de Jarvis (audio, WebSockets,
  subprocess) est asyncio. Aucun pont entre boucles d'événements, aucun thread de
  rendu à synchroniser — c'est le facteur décisif, plus que les fonctionnalités.
- Rendu par diff : redessiner un panneau à chaque token n'entraîne pas de
  scintillement ni de réécriture complète du terminal.
- Système de layout et CSS-like (`.tcss`) : le split vertical et le thème « iron »
  sont déclaratifs, donc modifiables sans toucher à la logique.
- `Binding` déclaratifs pour les raccourcis, y compris la gestion du focus entre
  panneaux (`Tab`).
- Rich sert déjà à la coloration syntaxique des diffs et au balisage.

Alternatives : `blessed`/`curses` imposent de réécrire layout, focus et rendu
incrémental à la main. Ink imposerait Node (voir ADR-0001).

## Contraintes assumées

`Ctrl+C` doit **quitter** (spécification) alors que Textual y met par défaut la
palette de commandes ou une copie : la liaison sera explicitement redéfinie.

`Ctrl+S` risque d'être avalé par le contrôle de flux XOFF du terminal.
`Ctrl+M` est **identique à `Enter`** au niveau du terminal (`\r`) : la liaison est
conservée telle que spécifiée, mais un alias sans ambiguïté sera fourni et cette
collision documentée dans l'aide. Ces deux points sont des faits du terminal, pas
des choix ; ils seront vérifiés sur la cible réelle en phase 4.

**Mesuré en phase 4**, à travers un vrai `pty.fork()`, et les deux prédictions
étaient fausses dans des sens opposés :

```
octets envoyés :  \r    \x13    \x0d    \x1bOQ  \x1bOR
touches reçues : enter  ctrl+s  enter    f2      f3
```

`Ctrl+M` n'est pas ambigu, il est **inatteignable** : Textual résout `\r` en
`enter`, donc une liaison `ctrl+m` ne se déclenche jamais, et lier `enter` à la
place couperait le micro à chaque ligne envoyée. `Ctrl+S` **arrive** : Textual
efface lui-même `IXON`/`IXOFF` sur le tty. Les alias `F2`/`F3` sont donc ce qui
rend ces deux actions joignables, et `F3` est conservé parce qu'un multiplexeur
peut réactiver le contrôle de flux en amont.

Le pilote de test de Textual injecte les touches directement : `pilot.press()`
ne prouve rien sur ce qu'un terminal délivre. Toute affirmation de ce genre se
mesure à travers un PTY.

Le rendu de la sortie tier C contient de l'ANSI brut : il faut le convertir en
balisage Rich (`Text.from_ansi`) et non l'injecter tel quel, sous peine de
corrompre l'écran.

## Conséquences

- L'UI ne parle jamais aux providers ni au vocal directement : elle consomme
  l'event bus et émet des intentions. Elle reste donc remplaçable, et le cœur
  testable sans terminal.
- Les widgets sont testables via le pilote de test de Textual, sans TTY réel.
