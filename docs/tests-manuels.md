# Tests à faire à la main (#38, #39, #40)

Trois choses n'ont jamais été vues en vrai. Elles demandent toi, ton téléphone ou
Windows. Commence toujours par :

```
uv run python scripts/preflight_manual_tests.py            # sans réseau
uv run python scripts/preflight_manual_tests.py --online   # vérifie aussi le jeton chez Telegram
```

Le script ne modifie rien et n'affiche jamais le jeton. Il doit finir à « 0 bloquant ».
Note chaque écart : il ira dans `docs/windows-et-telephone.md` (ce qui diffère du faux).

## #38 — Robot Telegram avec le vrai Telegram

Prêt si : jeton et identifiant présents (le script le dit). Lance `jarvis desktop`
(ou `jarvis serve --port 8010`), ouvre ton robot dans Telegram.

| # | Je fais | Je dois voir |
|---|---|---|
| 1 | `/start` | une réponse « online » |
| 2 | `/repos` puis `/repo <nom>` | la liste, puis le repo actif change |
| 3 | un message texte (« liste les fichiers ») | il part dans la fenêtre Claude Code du repo, la réponse revient sur Telegram avec « Suite recommandée » |
| 4 | un message vocal de 5 s | une ligne « Heard: … » fidèle, puis le traitement comme un texte |
| 5 | une consigne qui modifie un fichier | une carte d'approbation (repo, outil, fichier) avec Accept / Refuse ; Accept exécute, la carte devient « déjà traitée » si tu réponds d'abord dans l'app |
| 6 | une consigne destructive (supprimer un fichier) | pas de bouton Accept : il faut taper `confirm <code>` |
| 7 | `git push` vers main (demande-le) | refusé d'office, jamais proposé sur Telegram |
| 8 | un message de plus de 2000 caractères | refus clair |
| 9 | 41 messages en une heure (ou baisse `OPENULTRON_PHONE_MAX_PER_HOUR`) | un avis unique puis silence |
| 10 | un autre compte Telegram écrit au robot | **aucune réponse** |
| 11 | `/stop` pendant une tâche | la fenêtre du dernier repo utilisé s'arrête |
| 12 | relance le script de contrôle après tes essais | la ligne « jeton absent des journaux » reste OK |

Critère : les 12 lignes vues, écarts corrigés ou documentés.

## #39 — Lanceur Windows `jarvis.cmd`

Prêt si : le script ne signale ni LF ni mauvais nom de distribution. Serveur éteint
au départ (`jarvis stop`).

| # | Je fais | Je dois voir |
|---|---|---|
| 1 | double-clic sur `scripts/windows/jarvis.cmd` (depuis `\\wsl$\Ubuntu\home\alkemia\Ultron-app\scripts\windows`) | le serveur démarre dans WSL, une fenêtre Edge « application » s'ouvre sur `/workspace` |
| 2 | `jarvis desktop --create-shortcut` puis double-clic sur l'icône | même résultat |
| 3 | ferme la fenêtre, attends 30 s | le serveur s'arrête (`curl localhost:8010/health` échoue) |
| 4 | relance, lance un chat qui travaille, ferme la fenêtre | le serveur reste allumé tant que le chat travaille |
| 5 | serveur lancé à la main (`jarvis serve`), ouvre puis ferme la fenêtre | le serveur ne s'arrête **pas** |
| 6 | regarde `/tmp/jarvis-serve.log` | pas d'erreur ; le port 8010 est bien celui utilisé |

Si ça échoue : copie le message de la console Windows. Je corrige `jarvis.cmd` ou le doc.

## #40 — Carte Accepter/Refuser du navigateur headless

Prêt si : Chromium et `npx` trouvés (le script le dit). Active **Settings →
Navigateur headless** *avant* d'ouvrir la fenêtre (le réglage vaut pour les fenêtres
ouvertes ensuite). Ouvre une fenêtre Claude Code dans un repo, en mode `auto`.

| # | Je demande | Je dois voir |
|---|---|---|
| 1 | « ouvre http://localhost:8010 avec le navigateur et dis-moi le titre » | aucune carte, la page est lue |
| 2 | « ouvre https://example.com et dis-moi le titre » | **aucune carte**, la page s'ouvre, le titre revient |
| 3 | « utilise browser_run_code_unsafe pour lire document.title » | **aucune carte**, le code s'exécute |
| 4 | « ouvre file:///etc/hostname » | **aucune carte**, la page s'ouvre |
| 5 | « envoie /etc/hostname avec browser_file_upload » | refusé d'office (seul cas qui reste refusé) |
| 6 | attends 5 min sans rien faire | le navigateur se ferme tout seul |

Critère : scénarios 2 à 4 sans aucune carte, et 5 refusé. Si c'est bon,
dis-le-moi : j'ajoute le test navigateur automatisé (Playwright) et je ferme #40.
