# Retour au front : lot 2, routes

Travail local au-dessus du commit `9f0e8ff` et du lot 1. Il n'est **ni commité, ni poussé, ni déployé**.

- **Contrat complet :** [`openapi.json`](openapi.json), pris sur l'API lancée en local. Il ajoute 28
  routes à votre copie et n'en retire aucune.
- **Exemples réels :** [`examples/`](examples/). Chaque fichier contient la requête, le statut et la
  réponse obtenus en HTTP sur l'API locale en `LLM_MODE=fake`, avec un compte et des données fictifs.
  Les jetons et mots de passe sont masqués. Dans `status.json`, `storage` est `degraded` parce que
  le disque de la machine d'essai était presque plein.
- Les erreurs gardent la forme `{"detail": {"code", "message", "action"?, …}}`. Un champ invalide au
  sens du schéma donne le `422` habituel de FastAPI.

---

## 0. À lire avant de brancher : ce qui CHANGE sur l'existant

| # | Changement | Ce que le front doit faire |
|---|---|---|
| 1 | `POST /jobs/download` : plus de `409` « un job est déjà en cours ». `409 DOWNLOAD_LIMIT_REACHED` `{limit, active}` seulement au-delà de la limite. L'ancien corps (`job_id`, `status`) disparaît | Envoyer tout d'un coup (voir §1.3, **avec la réserve `max_jobs`**) |
| 2 | Qualité par défaut `1080p`. Avant, tout téléchargement était plafonné à **720p** | |
| 3 | `GET /videos` : pour un téléchargement, `thumbnail_url` devient une adresse **relative signée** (`/jobs/{id}/thumbnail?token=…`) quand le serveur a sa propre miniature. Les anciens gardent l'adresse distante, ou `null` | Résoudre l'adresse relative par rapport à l'API |
| 4 | `GET /projects` et `/projects/recent` masquent les projets **sans source** (rien n'est supprimé) | `include_empty=true` pour les revoir. Un projet tout juste créé sans source n'apparaît pas |
| 5 | `limits.max_clips` : 20 → **10**. Un classement de moins de 3 extraits est refusé **au lancement** (`422 SCENE_INVALID`, chemin `timeline`), pas à `/montage/validate` ni à l'enregistrement. Un ancien classement de 2 extraits relancé après modification est refusé | Lire `montage_rules` |
| 6 | `GET /clipper/costs` est public | |
| 7 | Le mail « bientôt supprimée » part **2 jours** avant (3 auparavant) | |
| 8 | `GET /shared/{token}` d'une vidéo indisponible répond bien `410` : il répondait **500** (bug) | |
| 9 | Les connexions créent une session. Un appareil déconnecté reçoit `401 Session fermée…` | Les anciens jetons restent valides jusqu'à expiration |
| 10 | `/me/settings` : thème `auto` et nouveaux champs. `queue` peut porter `previous_title` | |

---

## 1. État de chaque point

| Point | État |
|---|---|
| **1.1** Qualité | **Fait.** MP3 compris : lecture, miniature, partage, suppression, régénération |
| **1.2** Progression | **Fait**, avec une limite : `null` tant que yt-dlp n'imprime aucun pourcentage, ce qui peut durer tout le téléchargement d'un **extrait** coupé par ffmpeg |
| **1.3** Plusieurs à la fois | **Fait** |
| **1.4** Miniature en cours | **Fait** : `data.thumbnail_url` |
| **1.5** Limite d'une heure | **Fait** : `montage/config` → `download.max_full_seconds` |
| **1.6** Taille estimée | **Non fait** (facultatif) : nous n'avons pas d'estimation dont la fiabilité soit vérifiée |
| **2** `montage_rules`, `supported_sources`, limites | **Fait.** La liste des sources n'a **pas été vérifiée par de vrais téléchargements** |
| **3.1** Demande d'accès | **Fait** |
| **3.2** Connexion par mail | **Fait**, si **un seul** compte utilise l'adresse |
| **3.3** Mot de passe | **Fait** |
| **3.4** Profil | **Fait** |
| **3.5** Appareils | **Fait** |
| **3.6** Mes données | *(remplacé depuis par [`../lot4_archive/`](../lot4_archive/README.md))* **Partiel** : suppression du compte faite. La demande d'archive est **seulement enregistrée** : aucune archive n'est produite et aucune route admin ne la traite |
| **3.7** Historique des crédits | **Fait**, CSV compris |
| **3.8** Statistiques | **Fait** |
| **3.9** Préférences | **Fait.** `browser` est à appliquer par le front. Ce back n'envoie aucun mail `news` |
| **4.1 à 4.3** En cours | **Fait** |
| **5.1** Historique des analyses | **Fait**, mais `retention_ends_at` vaut toujours `null` (voir §4) |
| **5.2** Projet depuis une analyse | **Fait** |
| **5.3** Retirer une vidéo | **Fait** |
| **5.4** Origine, source, miniature | **Fait**, avec des `null` pour ce qui n'a jamais été enregistré (anciens téléchargements, montages par liens hors projet). Un MP3 n'a que la miniature de la plateforme |
| **5.5, 5.6** Résumé et projets vides | **Fait** |
| **5.7** Migration `done` | **Préparée** (88), appliquée uniquement sur la base jetable |
| **5.8** `prepared_languages` | **Fait** |
| **5.9** Pellicule | **Partiel** : pour une **analyse** dont la vidéo est sur le serveur. Rien pour un lien de montage jamais téléchargé |
| **6** Page partagée | **Fait** |
| **7.1 à 7.4** État du service | **Fait.** `GET /clipper/costs` est public |

Déjà existant et réutilisé : la file de tâches et la position, le suivi unifié, les liens de partage,
les URL signées, `attach_analysis`, la purge des fichiers.

---

## 2. Contrat

### Télécharger

`POST /jobs/download` accepte `quality` : `"1080p"` (défaut), `"720p"`, `"audio"` (MP3). La réponse
ajoute `requested_quality` et `quality` (`null` tant que le fichier n'existe pas).

- **Qualité obtenue :** elle vient du **petit côté** du fichier (une vidéo 1080×1920 est en `1080p`).
  La meilleure résolution sous la demande est prise. S'il n'y en a **aucune** en dessous, c'est la
  résolution au-dessus.
- `GET /videos` et `/videos/{id}` : `quality` (`"720p"`, `"audio"`… ou `null` pour les anciens),
  `requested_quality`, `media_type` (`video` ou `audio` : lire un MP3 dans `<audio>`).
- **Progression :** `progress` de 0 à 1, jamais en recul, y compris après une nouvelle tentative.
  Elle plafonne à 0,95 jusqu'à la fin, puis vaut 1. Même valeur sur `/tracking/active`, `/stream` et
  `/download/{id}`, avec `eta_seconds`.
- **Plusieurs (1.3) :** une fois ce back déployé, le front peut tout envoyer d'un coup, dans la limite
  de `download.max_active_per_user` (10).

> **Réserve levée** (voir [`../suppression_max_jobs.md`](../suppression_max_jobs.md)) : la limite
> `max_jobs` est supprimée, et la décision 1 du §4 n'a plus lieu d'être. Texte d'origine :
>
> **Réserve importante.** Un compte ne garde le fichier que de ses `max_jobs` derniers
> téléchargements, et `max_jobs` vaut **1 par défaut** en base. Avec cette valeur, de trois
> téléchargements envoyés ensemble, **seul le dernier terminé garde son fichier**. C'était déjà vrai
> en les enchaînant. Ne branchez pas l'envoi groupé avant que ce point soit tranché (§4, décision 1).

Exemples : `tracking_active`, `tracking_download_queued`, `montage_config`.

### Montage

`GET /montage/config` : `montage_rules`, `supported_sources`, `download`, `limits.max_clips` = 10.

### Compte

| Route | Corps → réponse | Erreurs |
|---|---|---|
| `POST /access-requests` (public) | `{email, link?}` → `201 {email, requested_at}` | `409 ACCESS_ALREADY_REQUESTED`, `422 ACCESS_EMAIL_INVALID`, `429 RATE_LIMITED` |
| `GET /admin/access-requests` | → `{total, items}` | `403` |
| `POST /auth/login` | `username` accepte l'adresse. **Utiliser le `username` de la réponse**, pas ce qui a été tapé | `401` |
| `POST /auth/password/forgot` (public) | `{email}` → `202 {message}`, identique que le compte existe ou non | `422 EMAIL_INVALID`, `429` |
| `POST /auth/password/reset` (public) | `{token, new_password}` → `{message}` ; déconnecte tout | `404 ACCOUNT_LINK_INVALID`, `422 PASSWORD_TOO_WEAK` |
| `POST /me/password` | `{current_password, new_password}` → `{access_token}` : **remplacer le jeton** ; les autres appareils sont déconnectés | `403 PASSWORD_INCORRECT`, `422 PASSWORD_TOO_WEAK` |
| `GET`/`PATCH /me/profile` | `{display_name}` → `{username, display_name, email, password_changed_at}` (`null` = inconnu) | |
| `POST /me/email` | `{email, password}` → `202` ; l'adresse change après confirmation | `403`, `422`, `429` |
| `POST /auth/email/confirm` (public) | `{token}` | `404 ACCOUNT_LINK_INVALID`, `409 EMAIL_ALREADY_USED` |
| `GET /me/sessions` | `{items: [{id, user_agent, created_at, last_seen_at, current}], current_listed}` (`current_listed: false` avec un ancien jeton) | |
| `DELETE /me/sessions/{id}`, `DELETE /me/sessions` | `204` (la seconde déconnecte **aussi** cet appareil) | `404 SESSION_NOT_FOUND` |
| `GET`/`POST /me/data-export` | `{request: {id, status, requested_at} \| null}` | `409 DATA_EXPORT_ALREADY_REQUESTED` |
| `DELETE /me/account` | `{password}` → `204` | `403`, `409 ACCOUNT_BUSY`, `409 ACCOUNT_DELETION_REFUSED` (admin) |
| `GET /me/credits/history?limit&offset` | `{total, items: [{id, action, label, detail, credits, balance_after, created_at}]}` ; actions `analysis`, `bonus_grant`, `bonus_removal` | |
| `GET /me/credits/history.csv` | CSV UTF-8 avec BOM, séparateur `;`. À télécharger avec le JWT (pas de lien signé) | |
| `GET /me/stats?period=all\|30d` | voir `examples/stats.json` | |
| `GET /me/stats/activity?days=7\|30\|90` | `{days, timezone, series: [{date, clips, montages, downloads, analyses}]}` | |
| `PATCH /me/settings` | `theme` (`dark` `light` `auto`), `subtitle_language`, `accent_color` (`yellow` `white` `pink` `blue`), `notifications` `{task, browser, expiry, news}` (partiel) | |

**Suppression d'un compte.** *(mise à jour : voir [`../suppression_compte.md`](../suppression_compte.md))*
Immédiate et irréversible. Les données et fichiers du compte sont effacés ; des statistiques
mensuelles anonymes, une preuve de suppression et les journaux sont conservés.

**Crédits.** Les mouvements antérieurs à la migration 86 viennent des dates réellement enregistrées,
avec `balance_after: null` (afficher « - »).

**Statistiques.** Un clip est un montage issu d'un moment. Un montage est un autre rendu
(`ranking` s'il a un classement). « Vidéos créées » compte aussi celles dont le fichier a disparu.
`storage` est l'état actuel, quelle que soit la période. Les sous-titres comptent les clips avec
sous-titres activés. `average_seconds` vaut `null` sans clip.

### En cours

- `GET /tracking/history?period=all|today|week&limit&offset` → forme de `types/api/taskHistory.ts`.
  7 jours, réussites et échecs, sans les annulations. `today` part de minuit à Paris et `week` du
  lundi. `credits_refunded` : seulement pour une analyse en échec (`true` si aucun crédit n'a été
  pris), sinon `null`. `video_id` vaut `null` pour une vidéo retirée.
- `queue.previous_title` : **uniquement une tâche du même compte**, la file étant commune à tous. La
  clé est absente s'il n'y en a pas. Ne pas la confondre avec la position, qui compte tout le monde.
- Rendu en file ou en cours : `data.thumbnail_url` = image de la source du premier extrait (moment,
  ou source d'un de vos projets), sinon `null`.

### Bibliothèque et projets

- `GET /clipper/history?clips=with|without` ajoute `moments_count`, `clips_count` (clips rendus),
  `channel_name`, `duration_seconds`, `moment_scores`, `retention_ends_at` (`null`),
  `files_expire_at` (date au plus tôt du retrait des fichiers vidéo, `null` s'ils sont déjà partis).
- `POST /clipper/sources/{id}/project` → `{project_id, created}`. Aucun crédit, idempotent.
  `404 SOURCE_NOT_FOUND`, `409 SOURCE_NOT_ANALYZED`.
- `DELETE /videos/{id}` → `{id, removed, freed_bytes}`. **Irréversible** : fichier effacé, lien
  coupé, ligne retirée. `DELETE /videos/{id}/file` garde son comportement.
- `GET /videos` : `origin` (`clip` `montage` `download`), `montage_type` (`compilation` `ranking` ou
  `null`), `source` `{title, channel, url}`.
- `GET /projects` et `/recent` : `moments_count`, `clips_count`.
- `prepared_languages` sur chaque moment de `GET /clipper/sources/{id}` (et du détail
  d'historique) : langues déjà prêtes pour le **passage par défaut entier** du moment (du premier
  début à la dernière fin de ses segments, à la milliseconde). Un passage raccourci ou allongé n'est
  pas couvert.
- `GET /clipper/sources/{id}/filmstrip` → `{image_url, columns, rows, frame_width, frame_height,
  interval_seconds, times, media_expires_at}` : **une planche**, de gauche à droite puis de haut en
  bas. `times[i]` est en secondes de la vidéo source. Au plus 60 images, espacées d'au moins 1 s.
  Erreurs `409 SOURCE_NOT_READY`, `410 SOURCE_FILES_EXPIRED`, `500 FILMSTRIP_FAILED`.

### Page partagée

`GET /shared/{token}` ajoute `owner_username` (`null` si l'identifiant est une adresse mail),
`is_owner` (session facultative ; absente, fausse ou fermée : `false`, sans erreur), `publication`
(`null` pour un téléchargement), `media_type`, `quality`.

### État du service

- `GET /status` (public, cache de 30 s). États : `operational`, `degraded`, `down`, `unknown`.
  Services : `api`, `queue`, `analysis`, `render`, `download`, `storage`. Chacun a 30 jours
  (`days`) et `availability_30d` : part des contrôles qui n'étaient pas `down`. **Un jour sans
  contrôle est `unknown` avec `null`** : une panne complète de l'API apparaît ainsi, pas comme une
  indisponibilité chiffrée.
- `task_durations` : moyenne sur 30 jours, `null` sans donnée. `queue_length` : tâches en attente.
- Incidents (admin) : `POST /admin/incidents` `{title, impact, components, status, message}`, puis
  `POST /admin/incidents/{id}/updates` `{status, message}` ; `resolved` clôt
  (`404 INCIDENT_NOT_FOUND`, `409 INCIDENT_CLOSED`). Les textes saisis par l'admin sont publics tels
  quels. Il n'y a pas de route pour modifier ou effacer un message.

---

## 3. Migrations et variables

### Migrations (`athena/initdb/`, retours arrière dans `athena/initdb_down/`)

| N° | Contenu |
|---|---|
| 85 | `orphee_jobs` : `requested_quality`, `quality` |
| 86 | Compte : demandes d'accès, limites de débit, sessions, liens à usage unique, demandes d'archive, mouvements de crédits (avec reprise de l'existant), préférences, thème `auto` |
| 87 | `removed_at`, source et miniature des téléchargements |
| 88 | **Données** : anciens projets Télécharger → `done`, état précédent sauvegardé. Peut être appliquée plus tard, ou pas |
| 89 | État du service : présence des workers, contrôles, incidents |

> **Ordre de déploiement :** appliquer 85, 86, 87 et 89 **avant** de démarrer ce code. Sans elles,
> la connexion, `GET /videos` et les téléchargements échouent. Aucune n'est appliquée
> automatiquement à une base existante. Les retours arrière de 85, 86, 87 et 89 effacent le contenu
> des tables et colonnes ajoutées.

Le contrôle d'état supprime ses propres mesures de plus de 31 jours. Aucune autre donnée n'est
supprimée par une tâche automatique de ce lot.

### Variables ajoutées (valeur par défaut)

`DOWNLOAD_MAX_FULL_SECONDS` (3600), `DOWNLOAD_MAX_ACTIVE_PER_USER` (10, réglage admin
`download_max_active_per_user`), `MONTAGE_RANKING_MIN_CLIPS` (3),
`MONTAGE_VERTICAL_WARNING_SECONDS` (180), `MONTAGE_DEFAULT_PASSAGE_SECONDS` (30),
`SUPPORTED_SOURCES` (`youtube:YouTube,twitch:Twitch,tiktok:TikTok`), `PASSWORD_MIN_LENGTH` (8),
`PASSWORD_RESET_TTL_MINUTES` (60), `EMAIL_CHANGE_TTL_MINUTES` (1440),
`PASSWORD_RESET_LIMIT_PER_HOUR` (5), `ACCESS_REQUEST_LIMIT_PER_HOUR` (5),
`PASSWORD_RESET_PATH` (`/reset-password`), `EMAIL_CONFIRM_PATH` (`/confirm-email`),
`SESSION_TOUCH_SECONDS` (60), `TRACKING_HISTORY_DAYS` (7), `FILMSTRIP_FRAMES` (60),
`FILMSTRIP_FRAME_WIDTH` (160), `STATUS_CHECK_INTERVAL_SECONDS` (60), `STATUS_HISTORY_DAYS` (30),
`STATUS_CACHE_SECONDS` (30), `STATUS_HEARTBEAT_SECONDS` (30), `STATUS_WORKER_STALE_SECONDS` (120),
`STATUS_FAILURE_WINDOW_MINUTES` (60), `STATUS_FAILED_TASKS_DEGRADED` (3),
`STATUS_QUEUE_WAIT_DEGRADED_SECONDS` (900).

Défauts modifiés : `MONTAGE_MAX_CLIPS` 20 → 10, `STORAGE_RENDER_EXPIRY_NOTICE_DAYS` 3 → 2. Une
valeur déjà écrite dans un `.env` ou dans un réglage admin l'emporte.

---

## 4. Décisions produit à confirmer

1. **`max_jobs`** (1 par défaut) : nombre de fichiers de téléchargement gardés par compte. Choix
   laissé **inchangé**. À relever, ou à remplacer par le seul quota de stockage, avant l'envoi groupé.
2. 10 téléchargements actifs par compte.
3. Mot de passe : 8 caractères au moins. Lien de réinitialisation : 1 h. Lien de nouvelle adresse :
   24 h. 5 demandes par heure.
4. **Pages du front à créer** pour les liens des mails : `/reset-password?token=` et
   `/confirm-email?token=`.
5. Archive des données : traitée à la main (à définir : qui, sous quel délai, quel contenu).
6. Suppression du compte : immédiate, sans délai de grâce. Un compte admin ne se supprime pas ainsi.
7. Une adresse partagée par plusieurs comptes ne permet pas de se connecter. La réinitialisation
   envoie alors un lien par compte.
8. Conservation des analyses : le serveur ne les supprime jamais, d'où `retention_ends_at: null`.
   Les 7 jours écrits dans le front ne correspondent à aucune règle du back.
9. `credits_refunded: true` pour une analyse en échec sans débit : faut-il plutôt ne rien afficher ?
10. Classement : minimum 3 au lancement.
11. Sources annoncées : YouTube, Twitch, TikTok, à confirmer par de vrais essais.
12. État : « dégradé » si les 3 dernières tâches terminées en une heure (au moins) ont toutes échoué
    pour une raison non permanente, ou si une tâche attend plus de 15 min. Une fonction suspendue par
    l'équipe est « en panne ».
13. Notifications par défaut : `task`, `browser`, `expiry` activées, `news` désactivée. Couleurs
    d'accent : les quatre de votre écran.

---

## 5. Ce qui a été vérifié, et ce qui ne l'a pas été

**Vérifié**
- Suite complète sur un **PostgreSQL 16 réel et jetable** : 1487 réussis, 2 ignorés, 77 échecs.
  Aucun de ces échecs n'est nouveau par rapport à la même suite lancée avant le lot 2. Ce sont surtout
  des tests de sous-titres : le ffmpeg local n'a pas `libass`.
- Les tests du lot 2 : `tests/test_{downloads,montage_rules,account,tracking,library,shared_status}_lot2.py`.
- Migrations 85 à 89 sur une base **déjà remplie** à l'état 84 : appliquées deux fois, aucune ligne
  perdue ; retours arrière puis réapplication.
- 38 appels HTTP sur l'API réelle en mode factice (`examples/`). L'API et le worker ont écrit
  `LLM_MODE=fake` au démarrage, sans trace d'erreur dans leurs journaux.
- Choix des formats avec le **vrai yt-dlp**, hors ligne, sur des listes de formats écrites à la main
  (horizontale, verticale, hauteur absente).

**Non vérifié**
- **Aucun vrai téléchargement** : ni qualité, ni MP3, ni progression sur la sortie réelle de yt-dlp,
  ni les sources Twitch et TikTok.
- Aucun parcours complet d'analyse, et rien dans les conteneurs Docker.
- Aucun mail réellement envoyé. Les destinataires et les liens sont testés avec l'envoi intercepté ; le
  rendu HTML des deux nouveaux mails n'a pas été vérifié.
- Aucun essai avec le front.
- Charge et concurrence réelle : seule la limite de téléchargements est testée en simultané.
- Les suppressions de fichiers n'ont été essayées que sur un stockage de test.

**Défauts repérés dans le code existant**
- Corrigé : la page partagée répondait 500 au lieu de 410 (5 tests déjà en échec passent).
- Corrigé : un redémarrage de l'API passait en échec les téléchargements encore dans la file.
- **Non corrigé** : deux tests de créneaux de `tests/test_task_queue.py` échouent par intermittence en
  suite complète (6 réussites sur 6 lancés seuls). Cause **supposée**, non prouvée :
  `acquire_resource_slot` utilise `IN (SELECT … LIMIT 1 FOR UPDATE SKIP LOCKED)`, qui pourrait
  attribuer deux créneaux à une tâche.
