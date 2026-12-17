---
name: ADD — Agentic Driven Development
description: Orchestrer un développement par agents avec TDD, revue indépendante, commits atomiques, Pull Request et merge. Utiliser ce skill dès que l'utilisateur demande une fonctionnalité, un correctif ou une amélioration à implémenter de bout en bout, à planifier les tests, à écrire les tests avant le code, à faire relire une branche, à ouvrir ou merger une Pull Request, ou à mentionner ADD, Agentic Driven Development, workflow multi-agents, TDD, plan → tests → code → review → ship.
---

# ADD — Agentic Driven Development

ADD est un pipeline de développement vérifiable. Il sépare cinq responsabilités pour éviter qu'un même agent planifie, implémente, valide et publie son propre travail.

| Rôle | Agent | Responsabilité |
|---|---|---|
| Planification des tests | `test-planner` | Transformer le besoin en scénarios TDD et critères observables |
| Écriture des tests | `test-writer` | Écrire un test RED minimal par scénario |
| Implémentation | `code-writer` | Écrire le code minimal qui rend le test GREEN |
| Revue | `reviewer` | Relire sans modifier et rendre un verdict bloquant/non bloquant |
| Git et livraison | `git-contributor` | Issue, branche, commits atomiques, PR, checks, merge et sync local |

Le parent joue le rôle d'orchestrateur. Il ne duplique pas le travail d'un agent : il leur transmet le contexte nécessaire et arbitre leurs résultats.

## Principes

1. **Un scénario à la fois.** Pas de plusieurs comportements mêlés dans un même test ou commit.
2. **RED observé.** Un test non exécuté ou passé immédiatement ne prouve rien.
3. **Test writer et code writer sont séparés.** Le codeur ne modifie jamais les tests ; le testeur ne modifie jamais la production.
4. **Revue indépendante.** Le reviewer ne corrige rien. Il rend un verdict que le parent transmet au code writer.
5. **Un commit atomique par tranche validée.** Le diff et le commit restent compréhensibles et réversibles séparément.
6. **Aucune publication avant preuve.** Merge via Pull Request seulement après revue sans constat Bloquant/Majeur, portes vertes et checks GitHub au vert ; aucun merge local ni push direct vers la base.
7. **Préserver le travail humain.** Jamais d'écraser une modification non liée, une branche divergente ou une opération Git en cours.

## Garde-fou d'exécution

Les agents de rôle n'utilisent que `.opencode/skills/add/scripts/add_guard.py` pour les commandes qui lisent l'état du dépôt, lancent les tests ou modifient Git. Ce garde-fou :

- n'accepte qu'une cible de test canoniquement située sous `tests/` et aucune option de sortie fichier ;
- exécute tests, Ruff et mypy dans une copie temporaire isolée par Bubblewrap : le dépôt original est monté en lecture seule, le réseau est coupé, et les fichiers de rôle `.opencode/**` sont exclus ; neutralise aussi `addopts`, l'autoload des plugins et le mode `fix` ;
- n'expose ni `ruff --fix` ni `ruff format`, et refuse les portes sans Bubblewrap plutôt que d'exécuter du code non isolé ;
- refuse un index déjà modifié, un glob ou un répertoire au staging, et restaure l'index après tout échec ;
- pousse uniquement la branche ADD courante vers son propre nom distant ;
- crée la Pull Request avec une base explicite puis vérifie sa branche, sa base et son HEAD ;
- lie l'artefact de revue parent-only à la branche, à la base, au numéro de PR et au SHA complet revu ;
- exige que la PR, sa base et son HEAD soient toujours identiques à l'artefact et que tous les checks soient verts avant `gh pr merge --merge` ;
- refuse le merge local et le push direct vers la base.

Ne remplace pas ce garde-fou par des commandes shell directes. Tous les rôles ont explicitement l'écriture sur `.git/**` refusée ; ils ne peuvent ni écrire, ni falsifier l'artefact de revue.

## Workflow

### 0. Préflight

1. Lis les instructions du dépôt : `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.md`, ADR et documentation utile.
2. Inspecte `git status`, la branche courante, le remote et les branches. Si le dépôt est sale ou si une opération Git est en cours, identifie précisément les changements et demande comment les traiter avant de continuer.
3. Vérifie qu'une issue ou une PR équivalente n'existe pas déjà.
4. Établis la base de travail : par défaut la branche d'intégration du dépôt ; si la branche courante contient déjà un travail utile et non mergé, demande si elle doit être conservée comme base.
5. Lance les portes de référence du dépôt et enregistre la baseline. Si elle est rouge avant le changement, arrête-toi et rends l'échec : ne construis pas silencieusement sur une base rouge.
6. Reformule le besoin en critères d'acceptation vérifiables. Si un critère est ambigu, demande une décision plutôt que de l'inventer.

### 1. Planifier les tests

Délègue à `test-planner` avec :

- le besoin et les critères d'acceptation ;
- les chemins et composants concernés ;
- les portes du dépôt ;
- les contraintes de sécurité et d'architecture.

Reçois un plan de scénarios ordonnés. Ajuste uniquement l'ordre ou le découpage si le plan mélange plusieurs comportements ; ne réécris pas le travail du planificateur.

### 2. Préparer GitHub

Délègue à `git-contributor` en mode `setup` pour :

- créer l'issue ;
- créer la branche depuis la base validée.

Transmets explicitement le mode, la base, le besoin et les critères d'acceptation. Vérifie son rapport avant toute modification de code.

### 3. Boucle TDD + revue

Pour chaque tranche du plan :

#### a. RED — `test-writer`

Transmets un seul scénario, le fichier cible et la commande ciblée. Le test writer doit :

1. écrire un test minimal dans `tests/**` ;
2. l'exécuter ;
3. rapporter le RED et sa raison.

Si le RED est une erreur accidentelle plutôt qu'un comportement absent, renvoie le scénario au test writer. Ne commence pas l'implémentation avant un RED valide.

#### b. GREEN — `code-writer`

Transmets le RED, la raison de l'échec, le scénario et les invariants. Le code writer :

1. modifie uniquement la production ;
2. écrit le code minimal ;
3. exécute le test ciblé puis les portes ;
4. rapporte les preuves GREEN.

Si le test writer et le code writer exigent le même fichier, arrête la tranche et redécoupe-la : leurs droits d'écriture doivent rester séparés.

#### c. REVIEW — `reviewer`

Transmets la base fixe, les commits de la tranche, le diff indexé et non indexé, les fichiers non suivis, le plan, les preuves RED/GREEN et le rapport du code writer. Le reviewer :

1. relit sans modifier et ouvre aussi les appelants, tests, configuration et exports hors diff ;
2. exécute les portes ;
3. classe ses constats ;
4. rend `APPROUVÉ` ou `À CORRIGER` ;
5. indique le SHA HEAD observé et n'accorde `Revue de merge: OUI` que sur un worktree propre dont le commit est entièrement relu.

Si le verdict est `À CORRIGER` :

1. ne merge pas et ne commite pas la tranche ;
2. transmets chaque constat Bloquant/Majeur au `code-writer` ;
3. fais relire le diff corrigé par le même reviewer ;
4. si un constat exige un changement de test, explicite cette exception dans le rapport : le test writer redevient propriétaire du test.

Continue jusqu'à un verdict `APPROUVÉ`. Après **trois cycles de correction sans progrès**, arrête-toi et rends à l'utilisateur les constats persistants et les choix requis ; ne boucle pas indéfiniment.

### 4. Committer la tranche

Après approbation de la tranche, délègue à `git-contributor` en mode `commit`. Le rapport doit montrer un diff propre, les fichiers explicitement stageés et un commit atomique Conventional Commit.

Vérifie que le commit contient uniquement la tranche validée. Continue avec la tranche suivante si le plan en contient d'autres.

### 5. Préparer et vérifier la Pull Request

Avant de merger :

1. Rejoue toutes les portes du dépôt.
2. Vérifie `git status`, le diff complet depuis la base et chaque fichier non suivi ; confirme qu'aucun fichier non lié, secret ou artefact n'est présent.
3. Délègue au `git-contributor` en mode `prepare` : il pousse la branche de tranche et crée la PR uniquement via `create-pr`, avec la base et l'issue explicites.
4. Reçois le numéro de PR, son URL, la branche et la base exacte. Vérifie que la PR contient les commits attendus et que rien d'inattendu n'y figure.
5. Exige une revue indépendante finale du HEAD committé, avec worktree propre et `Revue de merge: OUI`.
6. Si cette revue est approuvée, le parent enregistre la Pull Request avec `uv run python .opencode/skills/add/scripts/add_guard.py record-review <branche> <base> <n> <sha>`. Seul le parent possède cette permission ; l'agent Git ne peut ni créer, ni choisir, ni falsifier l'artefact.
7. Tout nouveau commit, changement de base ou changement de HEAD après cet enregistrement invalide l'artefact : refais la revue finale et réenregistre les quatre valeurs.

### 6. Merger et synchroniser

Délègue à `git-contributor` en mode `merge` avec des preuves explicites :

- revue finale approuvée ;
- tests, lint et types verts ;
- commits atomiques présents ;
- issue, Pull Request, branche et base corrects ;
- numéro de PR et SHA de revue transmis sans modification.

Le git contributor fusionne via `merge-pr <n>` seulement si l'artefact parent identifie encore exactement cette Pull Request, cette base et ce HEAD, et si tous les checks sont verts. Il synchronise ensuite le dépôt local. Aucun merge local ni push direct vers la base n'est permis.

Si un check GitHub échoue :

1. ne fusionne pas ;
2. rends le check et ses logs au parent ;
3. fais corriger par le code writer ;
4. fais réapprouver puis réessaie le merge.

## Règles Jarvis

- Portes : `uv run python .opencode/skills/add/scripts/add_guard.py pytest`, `... ruff`, `... mypy`.
- Tout passe par `core/events.py` et le bus typé.
- Le provider reste maître de ses permissions ; aucun flag d'auto-approbation n'est ajouté.
- La voix est une frontière de confiance : pas d'action de plugin sur un `VOICE_TEXT` non validé.
- Le code, les commentaires et les messages de commit sont en anglais ; la documentation du projet est en français.
- Une phase ou une tranche ne compte que si elle est testée, relue et démontrable par une commande.

## Rapport final

Rends un résumé unique contenant :

```markdown
## ADD terminé
- Besoin / issue : #N
- Branche et commits : ...
- Tests ajoutés : ...
- Boucle RED → GREEN → REVIEW : ...
- Portes : tests / ruff / mypy
- Pull Request et merge : #N, <SHA>
- Dépôt local : branche, HEAD, état
- Risques ou éléments volontairement laissés hors périmètre : ...
```

Si le flux s'arrête avant le merge, dis précisément à quelle porte il s'est arrêté et ce qui est nécessaire pour reprendre.
