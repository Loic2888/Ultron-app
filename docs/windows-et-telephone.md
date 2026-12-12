# Jarvis sous Windows et sur téléphone

## 1. Fenêtre d'application sous Windows (léger)

Le serveur Jarvis tourne dans WSL (Ubuntu), l'interface s'affiche dans une
fenêtre Edge « application » : pas d'onglets, pas de barre d'adresse, et
presque aucun surcoût (Edge est déjà là). Les terminaux restent de vrais
terminaux Ubuntu.

**Une fois**, dans WSL :

```
cd ~/OpenJarvis/frontend && npm run build
```

**Icône de bureau** (le plus simple) : depuis WSL, une fois, `jarvis desktop
--create-shortcut` crée l'icône « Jarvis » sur le bureau Windows. Un double-clic
démarre le serveur s'il ne tourne pas, puis ouvre la fenêtre. **Fermer la fenêtre
éteint le serveur** (après 30 secondes, pour laisser passer un rechargement).
Il reste allumé tant qu'un chat Claude Code travaille, et si le robot téléphone est
configuré (le téléphone a besoin du serveur).

**Au quotidien**, depuis WSL, sans icône :

```
jarvis desktop
```

Cela démarre le serveur (un seul processus Python léger, pas de Node ni de
Vite), puis ouvre la fenêtre Edge « application » sur Windows. Un serveur démarré par
`jarvis desktop` s'éteint quand la fenêtre se ferme ; `jarvis stop` l'arrête à tout moment. (`jarvis gui` reste là pour
développer : il lance Vite en plus.)

**Fenêtre sans bande de titre (comme VS Code)** — une seule fois :

1. Lance `jarvis desktop`, puis dans la fenêtre Edge : menu `…` → *Applications* →
   *Installer ce site en tant qu'application* (ou depuis un onglet Edge normal sur
   `http://localhost:8010/workspace`).
2. Ouvre l'application installée « Jarvis » (menu Démarrer ou bureau) : la bande
   bleue disparaît, seuls restent − ▢ ✕ dessinés dans l'app.
3. Pour que `jarvis desktop` ouvre directement cette fenêtre-là : dans
   `edge://apps`, ouvre les détails de Jarvis, copie son **ID** (32 lettres) et ajoute
   `export JARVIS_APP_ID=<l'ID>` à ton `~/.bashrc`.

Autres façons :

* double-cliquer `scripts/windows/jarvis.cmd` (démarre le serveur dans WSL s'il
  ne tourne pas, puis ouvre la fenêtre) — *non testé sur une vraie machine
  Windows*, ajuster `DISTRO` / `PORT` en haut du fichier si besoin ;
* ou, serveur déjà lancé (`jarvis serve --port 8010`), ouvrir
  `http://localhost:8010/workspace` dans Edge, puis menu `…` → *Applications* →
  *Installer ce site en tant qu'application*. L'icône « Jarvis » s'ouvre alors
  directement sur l'espace de travail.

> Le dossier `frontend/src-tauri` est le bureau **d'origine** d'OpenJarvis : il
> démarre son propre serveur (uv, ollama) et vérifie les mises à jour sur le
> dépôt d'origine. Il n'est **pas utilisé** ici. Une coque Tauri minimale reste
> possible plus tard si la fenêtre Edge ne suffit pas.

## 2. Jarvis depuis le téléphone (Telegram)

Le téléphone parle à Jarvis par un robot Telegram **privé**. Principe de
sécurité : le serveur ne fait que des appels **sortants** vers Telegram (aucun
port n'est ouvert sur ton réseau), et seul **ton** compte est écouté.

### Mise en place

1. Dans Telegram, parle à **@BotFather** : `/newbot`, choisis un nom. Il te
   donne un **jeton** (une longue chaîne). Ne le partage pas.
2. Parle à **@userinfobot** : il te donne ton **identifiant numérique**.
3. Ajoute ces deux lignes à ton fichier `.env.local` (celui que lit le lanceur
   `jarvis`), puis relance le serveur :

   ```
   OPENULTRON_PHONE_BOT_TOKEN=<le jeton>
   OPENULTRON_PHONE_OWNER_ID=<ton identifiant numérique>
   ```
4. Ouvre ton robot dans Telegram, envoie `/start`. Jarvis répond « online ».

Sans ces deux variables, la fonction est **désactivée**.

### Ce que le téléphone peut faire

Écrire à Jarvis comme dans le tiroir de l'application : ouvrir un projet,
lancer un chat Claude Code, lui envoyer une consigne, lire sa réponse.
Créer un dépôt ou supprimer (déplacer à la corbeille `~/.jarvis-trash`) demande
ton accord par **deux boutons** Accepter / Refuser, que toi seul peux presser.
Les chats Claude Code ouverts par Jarvis demandent toujours leurs propres
autorisations **sur l'écran du PC**.

Commandes : `/status` (état et usage de l'abonnement), `/stop` (interrompre),
`/new` (nouvelle conversation), `/help`.

Les actions « d'écran » (ouvrir un repo, un onglet) exigent que l'application
soit ouverte sur le PC ; sinon Jarvis répond qu'aucun écran n'est ouvert.

### Garde-fous

| Risque | Parade |
|---|---|
| Quelqu'un d'autre écrit au robot | Seuls l'expéditeur **et** la conversation privée portant ton identifiant sont traités ; tout le reste est ignoré **sans réponse**. |
| Ordre ancien exécuté plus tard | À chaque démarrage, les messages reçus pendant que le serveur était éteint sont **jetés**. |
| Abus ou boucle | 40 messages par heure, 2000 caractères par message, une tâche qui dépasse 15 minutes est interrompue. |
| Abonnement vidé à distance | Les nouvelles tâches sont refusées quand la fenêtre de 5 h dépasse 85 % ou la semaine 95 %. Le chiffre vient du robot lui-même (Ultron, suite recommandée, `rate_limit_event` des fenêtres suivies) **et** de celui que l'app a enregistré (`usage.json` : toutes ses fenêtres et sa sonde) ; un chiffre de plus de 10 minutes est ignoré (le prochain évènement le rafraîchit, sinon un chiffre élevé vu une fois bloquerait tout). |
| Fuite du jeton | Retiré de l'environnement des terminaux et de `claude` ; jamais écrit dans les journaux ; en cas de doute, `/revoke` auprès de @BotFather. |
| Vol du téléphone | La suppression ne fait que déplacer à la corbeille (récupérable) ; `/revoke` coupe l'accès. |

**Le robot est un relais, sans IA entre toi et Claude Code.** Ce que tu écris (ou dis en vocal) part
tel quel dans la fenêtre Claude Code du **repo actif** ; sa réponse revient sur Telegram. Pas de
modèle intermédiaire, donc pas de quota dépensé pour « transmettre ». Commandes :

- `/repo <nom> "consigne"` : change de repo **et** envoie la consigne à sa fenêtre en un seul message
  (guillemets autour du nom s'il contient des espaces : `/repo 'app jalon' corrige le build`).
- `/repo <nom>` seul ou « passe sur X » / « va sur X » / « travaille sur X » : change de repo (la phrase
  n'est prise pour un changement de repo que si X est **exactement** le nom d'un repo ; sinon c'est une
  consigne normale). Plusieurs correspondances : des boutons. Au retour sur un repo, sa dernière réponse
  et sa suite recommandée sont renvoyées. Un autre repo qui termine envoie **une seule ligne**.
- `/repos` (repos ouverts et état de leur fenêtre), `/status`, `/stop` (interrompt la fenêtre active),
  `/new` (le prochain message ouvre une nouvelle fenêtre).
- `/ultron <demande>` : demande à l'assistant Ultron (ouvrir un projet, GitHub, mail…), avec ses
  approbations par boutons. Rien n'est lancé sans cette commande.

Le premier message d'un repo ouvre une fenêtre dans l'app (il faut un navigateur ouvert sur l'app) ;
les suivants vont dans la même fenêtre. Le repo actif est gardé dans `~/.openjarvis/phone_state.json`.

**Fenêtres Claude Code lancées depuis le téléphone** : quand tu demandes à Ultron de travailler
sur un repo, il ouvre une fenêtre Claude Code dans l'app (il faut un navigateur ouvert sur
l'app) et le robot te **renvoie la réponse de la fenêtre à la fin de chaque tour** : nom du
repo, texte, fichiers modifiés. Une ligne « travaille encore » après 2 minutes, une ligne si la
fenêtre attend une approbation (voir ci-dessous). Les réponses trop longues
sont raccourcies (la suite est dans l'app). Le relais ne dépend pas d'Ultron : il continue
même si sa session s'arrête.

**Suite recommandée** : chaque réponse relayée se termine par « ➡️ Suite recommandée : … ».
Elle vient de la suggestion de `claude` lui-même (`prompt_suggestion`, attendue 8 s après la
fin du tour) ; à défaut (toujours au 1er message), le modèle du téléphone en écrit une d'une à
trois lignes à partir de la réponse, des fichiers modifiés et de l'état du repo (branche,
`git status`) : une petite requête `claude` sur l'abonnement, sans outil, jamais lancée
au-delà de 85 % (5 h) / 95 % (7 j). Le bouton **« Oui, fais-le »** (ou répondre « oui »
juste après) envoie la suggestion à **la même fenêtre**, par le même chemin que l'outil
`send_prompt` d'Ultron (mêmes vérifications de l'écran, mêmes plafonds) ; « Autre chose »
l'écarte. Pas de bouton quand la suggestion parle de supprimer, pousser, fusionner, créer un
repo, envoyer un mail ou déployer : demande-la à Ultron, elle passera par ton approbation. Pas
de recommandation quand la fenêtre a échoué, a été interrompue ou attend une approbation : la
ligne dit ce qui bloque. Une suggestion expire après 30 min ou dès qu'un autre message part
vers la fenêtre.

**Approbations des fenêtres depuis Telegram** (`phone_approvals.py`) : quand une fenêtre suivie
demande une permission, tu reçois une carte (repo, outil, fichier et modification, ou commande
exacte, secrets masqués) avec **Accept / Refuse** (jeton court, usage unique, même chemin que le
bouton de l'app). Si tu réponds d'abord dans l'app, la carte devient « Already handled in the
app » et ne sert plus. Le code trie avant d'envoyer :

| Demande | Sur Telegram |
|---|---|
| Écriture dans `.git`, `git push` vers main / forcé / sans branche nommée, réécriture d'historique, suppression absente de ta liste (y compris cachée par des guillemets, `bash -c` ou du code `python -c`), `sudo`, `\| sh`, sortie du bac à sable | **Aucune carte.** Refusée d'office pour un tour lancé depuis le téléphone ; pour un tour tapé dans l'app, elle attend l'app. |
| Destructif ou envoi vers l'extérieur (suppression listée, `mv`, `git push` sûr, `gh` qui écrit, `curl` qui envoie, `ssh`, outil MCP qui n'est pas une lecture, fichier hors du repo, `bash -c` / `python -c` / `eval`) | Bouton **Refuse** seulement ; pour accepter, taper le texte `confirm <code>` affiché. |
| Le reste (modification dans le repo, commande ordinaire) | **Accept / Refuse**. Pas de « tout accepter ». |

Sans réponse, une approbation d'un tour lancé depuis le téléphone est **refusée au bout de
10 min** (`OPENULTRON_PHONE_APPROVAL_SECONDS`) et tu en es prévenu. `/stop` interrompt Ultron
**et** la fenêtre du dernier repo utilisé depuis le téléphone (ses questions en attente sont
refusées).

Réglages facultatifs (même fichier) : `OPENULTRON_PHONE_MAX_PER_HOUR`,
`OPENULTRON_PHONE_MAX_TEXT`, `OPENULTRON_PHONE_TURN_SECONDS`,
`OPENULTRON_PHONE_WINDOW_SECONDS` (durée maximale d'un tour d'une fenêtre lancée depuis le
téléphone, 30 min par défaut : au-delà, la fenêtre est interrompue et tu es prévenu).
`OPENULTRON_PHONE_MODEL` (modèle qui répond sur le téléphone ; **`claude-sonnet-5-5`** par défaut ;
`/status` affiche le modèle réellement utilisé).

### Ce que Telegram voit

Le **texte** de tes messages et des réponses de Jarvis passe par les serveurs de
Telegram. Rien d'autre ne sort de la machine à cause de cette fonction. Ne
dicte pas de secret (mot de passe, clé) à Jarvis depuis le téléphone.

### À savoir

* Le robot ne doit tourner que sur **un** serveur à la fois : deux programmes
  qui lisent le même robot se gênent (Telegram renvoie une erreur de conflit).
* Le PC doit être allumé et le serveur lancé.
