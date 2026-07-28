# ADR-0006 — Configuration et plugins

- **Statut** : accepté
- **Date** : 2026-07-28

## Configuration

`~/.config/jarvis/config.toml` (XDG respecté, `$XDG_CONFIG_HOME` honoré), lu par
`tomllib` de la bibliothèque standard et validé par un modèle `pydantic`.

Précédence : valeurs par défaut < fichier < variables d'environnement < options de
la ligne de commande. Un fichier absent est un cas normal, pas une erreur : tout a
un défaut fonctionnel.

Le schéma de la spécification est conservé tel quel (`provider`, `tts`, `stt`,
`voice`, `theme`, `vad`), avec des sections pour ce que les mesures ont rendu
nécessaire (paramètres VAD, seuils audio, arguments par provider).

**Aucun secret dans `config.toml`.** Les clés API viennent de l'environnement ou
du keyring système. Motif : ce fichier finit dans des dotfiles versionnés.

## Plugins

Découverte par répertoire dans `~/.config/jarvis/plugins/*.py`, plus les plugins
intégrés. Chargement par `importlib`.

Un plugin déclare `PLUGIN` (nom, version) et une fonction `setup(bus, config)`.
Il ne reçoit **que** le bus (ADR-0005) et sa propre configuration. Pas de
référence au manager, à l'UI ni aux providers : la surface est étroite par
construction, donc l'ordre de chargement n'a pas d'importance et un plugin ne peut
pas corrompre une session.

Les points d'entrée `importlib.metadata` (paquets pip distribuables) sont un ajout
naturel plus tard ; le répertoire local suffit pour commencer, et rien dans le
design ne l'empêche.

### Sécurité

Un plugin est du code Python arbitraire exécuté avec les droits de
l'utilisateur — aucun bac à sable n'est promis. Ce serait une fausse garantie dans
un process qui pilote déjà des agents capables d'écrire sur le disque. Ce qui est
promis, et tenu : le chargement est **opt-in explicite** (rien n'est chargé sans
mention dans la configuration), la liste des plugins actifs est visible dans
l'UI, et les exceptions sont isolées.

Conséquence directe pour les plugins qui exécutent des actions (`shell.py`,
`docker.py`) : ils ne doivent jamais agir sur un `VOICE_TEXT` brut. Le vocal est
une entrée non fiable — un transcript est du texte produit par un modèle à partir
du bruit ambiant. Voir ADR-0007.

## Conséquences

- Une nouvelle option de configuration = un champ dans le modèle pydantic.
- Un plugin ne peut casser qu'une chose : lui-même.
- Les exemples de la spécification (`spotify`, `homeassistant`, `git`) sont des
  démonstrations de la couche, pas des livrables du cœur ; un seul plugin de
  référence sera fourni pour valider le contrat.
