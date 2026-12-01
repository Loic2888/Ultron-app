# Agents spécialisés

Petits experts que **les fenêtres Claude Code et Ultron** peuvent appeler (premier
cas : un agent cybersécurité).

## Comment ça marche
- Un agent = un **sous-agent Claude Code** : un fichier markdown
  `~/.claude/agents/ultron-<nom>.md` (en-tête : `name`, `description`, `tools`,
  `model` ; le corps = les instructions). Vérifié avec un vrai `claude` : il
  l'annonce dans sa liste d'agents.
- Toutes les fenêtres Claude Code le voient seules, et il agit avec les boutons
  Accepter/Refuser habituels (rien de plus à configurer).
- **Ultron** : l'outil `list_agents` (lecture) donne les noms ; pour s'en servir il
  ouvre une fenêtre Claude Code dans le bon projet et envoie
  « Use the <nom> agent to <tâche> ». Les garde-fous restent ceux de la fenêtre.
- Page **Agents → Specialists** : créer (vide ou depuis un modèle : `jason-bourne`, `gandalf`, `cybersecurity`),
  modifier, supprimer, et **Use** (ouvre une fenêtre dans le repo actif et lui
  demande d'appeler l'agent).

## Règles de sécurité
- L'application ne gère que les fichiers qui commencent par `ultron-` ; elle ne lit,
  ne modifie ni ne supprime aucun autre agent. Les liens symboliques sont ignorés.
- Nom, liste d'outils et modèle viennent de listes fixes ; rien n'est exécuté par le
  serveur.
- **Supprimer** déplace le fichier vers `~/.jarvis-trash` (récupérable).
- Le modèle `cybersecurity` travaille sur une branche `security/fix-…`, jamais sur
  main, ne pousse pas, n'affiche jamais un secret, ne supprime rien.

- Le modèle `gandalf` (dossier mémoire propre) fait deux métiers : **A** issue
  terminée → vérifie les critères de l'issue, lance tests unitaires, d'intégration
  (base fictive jetable) et navigateur, puis pousse la branche et ouvre la PR avec
  les tests réalisés, sinon rend un rapport de ce qui manque ; **B** revue d'une PR
  → mêmes tests dans un worktree séparé **sur la fusion de la PR avec le main le plus récent** (ordre : triage, fusion, critères de l'issue, relecture, statique, unitaires, intégration, recette ; en revue il rassemble tous les problèmes dans un seul commentaire, sur votre propre PR il s'arrête au premier bloquant) (conflit = arrêt ; un échec déjà présent sur main est signalé à part), puis un commentaire « Ready to merge » ou
  « Changes requested ». Verdict prêt : commentaire puis **approve GitHub** (impossible sur sa propre PR : commentaire seul). Il ne fusionne ni ne ferme jamais une PR, ne demande pas de modifications en formel, ne
  pousse jamais sur main, n'utilise que des données fictives, et n'exécute pas le
  code d'une PR venant d'un fork (lecture seule). Push et commentaire passent par
  Accepter/Refuser.

## Pour aller plus loin (non fait)
- Appel d'un agent par une tâche planifiée ou par le téléphone sans fenêtre ouverte.
- Plafond de coût par agent ; bibliothèque de modèles supplémentaires.
