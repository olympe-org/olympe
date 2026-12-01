# Projets, « Mes vidéos » unifié, partage et suivi (guide du front)

Chaque parcours du front (télécharger, monter, clips IA) est un **projet**
sauvegardé côté serveur et repris à la bonne étape. Les vidéos produites
(rendus et téléchargements) sont réunies dans **Mes vidéos**, avec épingle et
lien de partage révocable. Le **suivi** de toutes les tâches passe par un seul
flux.

Code : `orphee/app/projects/`, `orphee/app/videos/`, routeurs
`routers/projects.py`, `routers/videos.py`, `routers/shared.py`,
`routers/tracking.py`, liens front dans `app/deeplinks.py`. Migrations :
`athena/initdb/79_orphee_projects.sql`, `80_orphee_video_pins_shares.sql`.

Principes communs :

- **Rien n'est jamais effacé** : un projet archivé, une source retirée ou
  remplacée, une sélection écartée, un lien révoqué sont *marqués* (date +
  raison). Seuls les brouillons d'état d'étape (`states`) sont réécrits.
- Un projet ou une vidéo d’un autre compte renvoie **404** (admin compris, comme pour
  les projets). Jamais de coût ni de token IA dans ces réponses.
- Erreurs métier : `{code, message, action?}` (voir `error_catalogue.md`) ;
  contenu invalide : `422 PROJECT_INVALID` avec `errors: [{path, message}]`.
- Authentification : `Authorization: Bearer <JWT>`, sauf la page publique
  `/shared/{token}`.

Sommaire : [Projets](#projets) · [Sauvegarde automatique](#sauvegarde-automatique)
· [Sources](#sources) · [Sélections](#sélections) · [Rattacher une tâche](#rattacher-une-tâche-à-un-projet)
· [Mes vidéos](#mes-vidéos) · [Partage](#partage) · [Suivi](#suivi-unifié)
· [Coûts en crédits](#coûts-en-crédits) · [Textes de publication](#textes-de-publication) · [Recherche YouTube](#recherche-youtube) · [Réglages](#réglages-de-lutilisateur) · [Liens profonds](#liens-profonds) · [Limites](#limites) · [Erreurs](#erreurs)

---

## Projets

| Champ | Valeurs |
|---|---|
| `type` | `download`, `montage`, `clips_ai` |
| `step` | `source` → `selection` → `montage` → `launch` → `done` |
| `status` | `active`, `done` (quand `step` = `done`), `archived` |

`GET /montage/config` → `projects` donne types, étapes, version de schéma des
états et limites.

| Route | Rôle |
|---|---|
| `POST /projects` | Crée un projet à l'étape `source`, nommé automatiquement. Corps : `type`, `title?`, `source?` (première source), `states?`, `scene?`. Renvoie le projet complet. |
| `GET /projects` | Mes projets (résumés, sans états ni scènes). Filtres : `type`, `status` (absent = tous sauf archivés), `step`, `q`, `created_after/before`, `updated_after/before` ; `order` (`-updated_at` par défaut) ; `limit` (1–100, 20), `offset`. Réponse : `{total, items, media_expires_at}`. |
| `GET /projects/recent` | Mes projets non terminés, les plus récents d'abord (`limit` 1–20, 5) : « reprendre où j'en étais ». |
| `GET /projects/{id}` | Projet complet : `states`, `scene`, `sources`, `selections` (avec leur scène), `tasks`, `batches`, `videos`. `?scenes=false` allège la réponse. |
| `PATCH /projects/{id}` | Sauvegarde partielle (voir ci-dessous). |
| `DELETE /projects/{id}` | **Archive** le projet ; ses tâches et vidéos restent. Les tâches en cours continuent. |
| `POST /projects/{id}/restore` | Rouvre un projet archivé. |

Chaque élément de liste et chaque projet porte `resume_url` : le lien front qui
rouvre le projet à son étape (`{APP_URL}/studio/{id}?step=…`). Les miniatures
sont des URLs signées utilisables dans `<img>` jusqu'à `media_expires_at`.

## Sauvegarde automatique

`PATCH /projects/{id}` est fait pour être appelé **très souvent**. Seuls les
champs envoyés changent :

```jsonc
{
  "title": "Mon top 5",
  "step": "montage",
  "states": {                       // {étape: état}. Un état REMPLACE l'ancien ; null l'efface
    "montage": { "schema_version": 1, "preset_id": "top", "ui": { "tab": "texts" } }
  },
  "scene": { "version": 1, "...": "..." },   // scène en cours (type montage) ; null l'efface
  "revision": 12                    // facultatif : révision connue du client
}
```

Réponse légère : `{id, type, step, status, title, revision, updated_at, changed}`.
`?full=true` renvoie le projet complet.

- **Idempotent** : une sauvegarde identique n'écrit rien (`changed: false`,
  `revision` inchangée) ; elle peut être rejouée sans risque.
- **Deux onglets** : `revision` augmente de 1 à chaque modification réelle. En
  renvoyant la révision connue, un onglet en retard reçoit
  `409 PROJECT_REVISION_CONFLICT` au lieu d'écraser l'autre.
- **États d'étape** : un par étape de `source`, `selection`, `montage`,
  `launch` (`done` n'en a pas). Chaque état porte `schema_version` (**1**) et
  `ui`, objet libre du front (profondeur ≤ 8). Champs propres :
  `selection.active_source_id` ; `montage.preset_id`, `montage.publish_language`,
  `montage.active_selection_id` ; `launch.title`, `launch.publish_language`.
  Tout champ inconnu est refusé. Version non prise en charge → `422`.
- **Scène** : le serveur ne vérifie que `version` et la taille ; la validation
  complète (`SCENE_INVALID`) a lieu au lancement (voir `montage_scene_v1.md`).
- Un projet **archivé** refuse les modifications de ses sources et sélections
  (`409 PROJECT_ARCHIVED`) ; le restaurer d'abord.

## Changer quelque chose en route

Principes (spec UX 3.2) : on peut revenir à **n'importe quelle étape déjà atteinte** sans rien
perdre ; modifier une étape n'invalide que ce qui en **dépend**, et jamais sans dire précisément
ce qui sera perdu. Rien n'est supprimé : ce qui est « retiré » est marqué (date + raison).

- **Nom** : généré à la création (titre de la première source ; sans source « Nouveau montage »,
  « Nouveau téléchargement » ou « Clips IA » selon le type), renommable par `PATCH {"title"}`. Jamais vide :
  un nom vide est refusé (`422`).
- **Étapes** : `step` = où le projet en est, **`furthest_step` = la plus avancée atteinte** (elle ne
  recule jamais). Les étapes jusqu'à `furthest_step` sont cliquables ; revenir en arrière ne touche à
  rien (états, sélections, scènes). Migration : `84_orphee_projects_furthest_step.sql`.
- **Type** : change seulement quand ça a un sens : `download → montage` (« Monter ce passage »),
  `clips_ai → download` (« Télécharger les extraits bruts », qui lance ensuite des téléchargements sans
  montage). Tout autre changement : `422` à `type`. Les états et la scène sont conservés.
- **Une tâche déjà lancée n'est jamais annulée** par une modification ou une navigation : seule
  l'annulation explicite l'arrête.

| Ce que l'utilisateur change | Ce qui est perdu | Ce qui est gardé |
|---|---|---|
| La **vidéo** d'une source (`url`) | ses passages (écartés, `source_changed`) ; le lien avec l'analyse | le style de montage, les autres sources, les moments de l'ancienne analyse (historique) |
| **Retirer** une source | ses passages (écartés, `source_removed`) ; le lien avec l'analyse | idem |
| La **plage d'analyse IA** d'une source déjà analysée | rien : l'analyse devient « à refaire » (`analysis.stale`), une nouvelle analyse coûte des crédits | passages, moments de l'ancienne analyse (historique) |
| Les **passages** ou les bornes d'un moment | rien | le montage de cet extrait |
| Le **style** de montage | rien | tout |

**Confirmation.** Pour un changement qui fait perdre quelque chose (lignes 1 à 3), le front demande
d'abord ce qui le serait, affiche le texte renvoyé, puis confirme :

| Appel | Résultat |
|---|---|
| `PATCH` / `DELETE …/sources/{sid}?confirm=false` | **aperçu**, rien n'est écrit : `{dry_run: true, requires_confirmation, impacts, kept, confirmation_message}` |
| même appel sans `confirm` | s'il n'y a rien à perdre : appliqué. Sinon `409 PROJECT_CONFIRMATION_REQUIRED` avec les mêmes `impacts` / `kept` |
| même appel avec `?confirm=true` | appliqué |

```jsonc
// PATCH /projects/{id}/sources/{sid}?confirm=false   { "url": "https://www.youtube.com/watch?v=bbbbbbbbbbb" }
{ "dry_run": true, "requires_confirmation": true,
  "impacts": [ { "code": "selections_discarded", "count": 3, "message": "Changer de vidéo va retirer tes 3 passages." } ],
  "kept":    [ { "code": "montage_style", "message": "Ton style de montage est conservé." } ],
  "confirmation_message": "Changer de vidéo va retirer tes 3 passages. Ton style de montage est conservé. Continuer ?" }

// changer la plage d'une source déjà analysée
{ "dry_run": true, "requires_confirmation": true,
  "impacts": [ { "code": "analysis_outdated", "credits": 68, "message": "Changer la plage d'analyse demande une nouvelle analyse (68 crédits)." } ],
  "kept":    [ { "code": "analysis_history", "message": "Les moments de l'ancienne analyse restent dans l'historique." } ],
  "confirmation_message": "Changer la plage d'analyse demande une nouvelle analyse (68 crédits). Les moments de l'ancienne analyse restent dans l'historique. Continuer ?" }
```

Codes d'`impacts` : `selections_discarded` (`count`), `analysis_detached`, `analysis_outdated`
(`credits`) ; de `kept` : `montage_style`, `analysis_history`. Le coût en crédits vient du serveur
(jamais écrit en dur côté front). Un changement invalide reste refusé (`422`) avant toute confirmation.

## Sources

| Route | Rôle |
|---|---|
| `POST /projects/{id}/sources` | Ajoute une source : `url` (http/https), `title`, `channel_name`, `duration_seconds`, `thumbnail_url` (ce que le `probe` a affiché), `analysis_range: {start, end}` (null = vidéo entière). **Idempotent** : une URL déjà présente est renvoyée telle quelle (`created: false`). |
| `PATCH /projects/{id}/sources/{sid}` | Modifie la source. Changer `url` **écarte** les sélections de cette source (leurs réglages de style sont conservés, l'ancienne URL va dans l'historique) ; changer `analysis_range` marque l'analyse « à refaire ». **Avec confirmation** si quelque chose est perdu (voir ci-dessus). |
| `DELETE /projects/{id}/sources/{sid}` | Retire la source (marquée) ; ses sélections sont écartées. Même confirmation. |

Dans la réponse : `analysis: {source_id, stale}` (dernière analyse lancée ;
`stale: true` = la plage a changé depuis, à refaire) ou `null`.
Aucune tâche en cours n'est annulée par ces changements.

## Sélections

Plages manuelles ou moments IA retenus.

| Route | Rôle |
|---|---|
| `POST /projects/{id}/selections` | `source_id`, `kind`, puis : `range` → `segments` obligatoires ; `moment` → `moment_id`, `segments` facultatifs (par défaut les bornes proposées par l'IA). `label?`, `scene?`. |
| `PATCH …/selections/{sel}` | `segments`, `label`, `position`, `scene` (null l'efface). Changer les passages **conserve le montage** de l'extrait. Réponse avec `changed`. |
| `DELETE …/selections/{sel}` | Écarte la sélection (marquée, `discarded_reason = user`). |

`segments` : `[{"start": 12.0, "end": 41.5}, …]`, secondes de la vidéo source.
Les bornes ajustées vivent dans la sélection : **le moment proposé par l'IA
n'est jamais modifié**, et ses bornes d'origine sont renvoyées à côté (`original_segments`, `null`
pour une plage manuelle ; `modified: true` quand l'utilisateur les a ajustées) : « Proposition IA »
renvoie `original_segments` dans `PATCH …/selections/{sel}` (`segments`), sans appel de plus. Raisons d'une sélection écartée : `user`,
`source_changed`, `source_removed`.

## Rattacher une tâche à un projet

Les endpoints de lancement acceptent un `project_id` **facultatif** (vérifié
avant toute écriture : le sien, non archivé, sinon `404`/`409` sans crédit
consommé) :

- analyse clipper (`POST /clipper/…`) ;
- téléchargement simple (`POST /jobs`) ;
- rendu et lot de montage (`POST /montage/renders`, `POST /montage/batches`).

Une **régénération** reste dans le projet d'origine. `GET /projects/{id}`
liste ensuite `tasks` (`kind` = `analysis`, `download`, `render`, suivies via
`/tracking/{kind}/{id}`), `batches` et `videos`.

## Mes vidéos

Rendus (`kind: render`) **et** téléchargements simples (`kind: download`)
dans une seule liste.

| Route | Rôle |
|---|---|
| `GET /videos` | Filtres : `kind`, `origin` (`clip`, `montage`, `download`), `shared`, `status` (`ready`, `expired`, `evicted`, `deleted`), `pinned`, `project_id`, `q`, `created_after/before`. Toujours MES vidéos, admin compris (`user_id` : `400`). Tri `sort` : `created_at` (défaut), `finished_at`, `title`, `duration`, `size`, `expires_at` ; `order` `asc`/`desc` ; `limit` 1–100, `offset`. Réponse : `{total, counts, items, media_expires_at}` (voir ci-dessous). |
| `GET /videos/{id}` | Un élément ; pour un rendu, `render` = rendu complet (scène, avertissements) pour « Modifier » / « Régénérer ». |
| `PUT /videos/{id}/pin` · `DELETE …/pin` | Épingle / désépingle. Une vidéo épinglée **n'expire jamais**, mais le quota la compte **et peut l'évincer**, comme une autre (la plus ancienne d'abord). Idempotent. Réponse : `{pinned, pinned_count, pinned_max}`. |
| `POST /videos/{id}/play-url` | URL signée de lecture (`<video src>`, `Range` accepté ; `&download=1` pour télécharger), liée à l'utilisateur et à la vidéo. |
| `POST /videos/{id}/regenerate` | Relance une vidéo dont le fichier n'est plus là (`201`) ; `409` si le fichier existe encore, si une régénération est en cours ou si elle est déjà faite (voir « Régénération »). |
| `DELETE /videos/{id}/file` | Supprime le **fichier** (libère de l'espace) ; la vidéo reste dans la liste (`deleted`) et peut être régénérée. |

Élément de liste : `id`, `kind`, `title`, `duration_seconds`, `width`,
`height`, `thumbnail_url`, `status`, `status_label`, `can_regenerate`,
`file_size_bytes`, `expires_at` (téléchargement : 48 h ; rendu : 30 jours, par
défaut), `pinned`, `project_id`, `file_url`,
`regenerate_url`, `regenerated_id`, `link` (page dans le front), `share`,
`publication`, `moment_id`, `batch_id`, `language`, `file_deleted_at`,
`created_at`, `finished_at` (+ `user_id` pour un admin).
`publication` = textes prêts à copier (titre, description, hashtags, crédits
des sources) dans la langue de publication ; `null` pour un téléchargement.

Aucune route de l'utilisateur ne donne accès aux vidéos d'un autre compte, admin compris (`404`).
Un admin les consulte, en lecture seule et avec journal, par `/admin/users/{user_id}/videos`
([administration.md](administration.md)).

### Onglets, compteurs et défilement

- **Par 25** : `limit=25`, puis `offset=25`, `50`… jusqu'à `total`. Le décalage compte les lignes : après un retrait,
  recharger depuis le début (ou reculer `offset` d'autant), sinon un élément est sauté.
- **`origin`** sépare les clips des montages (`kind=render` les réunit).
- **`shared=true`** : lien **actif** seulement (ni révoqué, ni expiré, fichier présent) ; `shared=false` : le reste.
- **`counts`** `{all, clip, montage, download, pinned, shared}` : sur **toute** la Bibliothèque. Seuls `created_after`
  et `created_before` s'y appliquent ; ni les autres filtres ni la page ne les changent. `total` suit tous les filtres.
  `counts.pinned` compte les lignes épinglées, qui n'est pas forcément `pinned_count` (limite d'épingles).
- **Date de la période : `created_at`** (borne `after` incluse, `before` exclue ; envoyer des dates avec fuseau). Une
  régénération garde le `created_at` de l'original mais reçoit un nouveau `finished_at` : le front doit dater et
  regrouper les cartes sur `created_at`, sinon une vieille vidéo régénérée s'afficherait « aujourd'hui » dans une
  période ancienne.
- **`can_regenerate`** : vrai seulement si le fichier est parti **et** qu'aucune régénération n'est en file, en cours ou
  faite (`regenerated_id` à `null`) ; `regenerate_url` suit la même règle.
- Admin (`GET /admin/users/{user_id}/videos`) : `origin` et `counts` sans `shared` ; pas de filtre `shared`.

### Régénération : une seule ligne par vidéo

Une vidéo et ses régénérations forment une **famille** (`videos/regeneration.py`). Rien de plus n'est enregistré : la
famille se lit dans `previous_job_id` / `previous_render_id`. **Aucune migration** ; les données existantes sont regroupées.

- **Une à la fois.** `409 REGENERATION_IN_PROGRESS` tant qu'une relance de la vidéo est en file ou en cours
  (`regeneration_id` ; `null` pendant que la première demande est encore en train de la créer). Vaut aussi pour
  `/jobs/{id}/regenerate`, `/montage/videos/{id}/regenerate`, la route admin et un `/retry` à l'identique.
- **Déjà faite.** `409 VIDEO_REPLACED` (`regenerated_id`) : régénérer ou retirer une vidéo remplacée est refusé. Un écran
  resté ancien ne peut donc pas retirer la nouvelle.
- **Une ligne.** Tant que la relance n'est pas prête, l'ancienne reste seule listée. Ensuite la nouvelle prend sa place :
  `created_at` est **celui de l'original** (tri et filtres `created_after/before` compris ; `sort=finished_at` aussi).
  `finished_at` et `expires_at` sont ceux du nouveau fichier. `total` compte une ligne par famille.
- **Anciennes adresses.** `GET /videos/{ancien id}` répond toujours, avec `regenerated_id`.
- **`regenerated_id`** : la vidéo qui a remplacé celle-ci, sinon sa régénération **en file ou en cours** ; jamais une
  relance échouée ou annulée.
- **Retrait** (`DELETE /videos/{id}`, ou `DELETE /jobs/{id}` d'un téléchargement terminé) : toute la famille sort de la
  Bibliothèque (fichiers supprimés, liens révoqués) et une régénération en cours est annulée ; si elle se termine quand
  même, elle reste hors de la Bibliothèque. Supprimer par `/jobs/{id}` une relance échouée ne touche pas l'original.
- **Ce qui n'est pas une régénération** : `/montage/renders/{id}/retry` d'une vidéo encore disponible, ou avec une scène
  modifiée, donne une **deuxième** vidéo. `retry` à l'identique d'une vidéo sans fichier, ou d'une régénération échouée,
  est une régénération.
- Des copies faites en double avant cette règle forment une ligne : celle qui a son fichier, de préférence épinglée,
  sinon la plus récente.

## Partage

Un seul lien **actif** par vidéo ; en créer un nouveau révoque l'ancien. Le
jeton est opaque et vérifié en base : il est révocable.

| Route | Rôle |
|---|---|
| `POST /videos/{id}/share` | Corps `{"duration": "24h" \| "48h" \| "7d" \| "until_file_expires"}` (défaut `48h`). `201`, `{url, token, duration, expires_at, created_at}`. `until_file_expires` : le lien vit autant que le fichier. `expires_at` n'annonce jamais une date après celle du fichier (`docs/storage.md` §12). |
| `GET /videos/{id}/share` | Le lien actif ou `{"share": null}`. |
| `DELETE /videos/{id}/share` | Révoque (idempotent) : le lien répond aussitôt « invalide ». |

Page publique, **sans authentification** (le jeton suffit, il n'ouvre aucun
autre endpoint) :

| Route | Rôle |
|---|---|
| `GET /shared/{token}` | `{status, kind, title, duration_seconds, width, height, file_size_bytes, link_expires_at, thumbnail_url, file_url, download_url}`. |
| `GET /shared/{token}/file` | MP4 en lecture (`Range` → 206). |
| `GET /shared/{token}/download` | Même fichier, téléchargement forcé. |
| `GET /shared/{token}/thumbnail` | Miniature JPEG. |

Deux échecs à afficher différemment : **`404 SHARE_LINK_INVALID`** (lien
inconnu, expiré ou révoqué) et **`410 SHARE_VIDEO_UNAVAILABLE`** (lien valable
mais fichier expiré, évincé ou supprimé ; contient `status` et `title`). Lire
une vidéo partagée la protège de l'expiration pendant la lecture.

## Suivi unifié

Le suivi d'une tâche : `GET /tracking/{kind}/{id}` (polling) et
`GET /tracking/{kind}/{id}/stream` (SSE), `kind` ∈ `download`, `analysis`,
`render`, `source_files`. Enveloppe commune :
`{kind, id, status, phase, progress, message, error, updated_at, step, queue, eta_seconds, data}` : `step` = libellé français prêt à afficher, `queue` = `{position, label}` (« En attente, 2e dans la file ») tant que la tâche attend, `eta_seconds` = temps restant estimé (détails dans `montage_scene_v1.md`, « Format unique de suivi »).

Pour **toutes mes tâches** :

- `GET /tracking/active` : tâches actives + terminées depuis
  `recent_hours` (24 h), les actives d'abord. Réponse :
  `{items, recent_hours, server_time}`. Chaque item = l'enveloppe ci-dessus +
  `title`, `project_id` et `result_url` (lien front vers le résultat quand la
  tâche a **réussi** : analyse → étape `selection` du projet ; vidéo → page de
  la vidéo ; sinon `null`).
- `GET /tracking/stream` : **un seul flux SSE** : à la connexion, mes tâches
  actives ; ensuite chaque création, progression et fin, même enveloppe que
  `/active`. Un événement n'est renvoyé que si l'enveloppe a changé ; un
  commentaire `: keepalive` toutes les ~15 s garde la connexion ouverte.

Lecture du SSE : `fetch` + `ReadableStream` avec l'en-tête
`Authorization: Bearer <JWT>` (**pas** `EventSource`, qui ne sait pas envoyer
d'en-tête). Aucun jeton n'est jamais mis dans l'URL du flux.

## Coûts en crédits

`GET /clipper/costs` (JWT) : le coût en crédits de chaque action, **avant de la lancer**. Le front
n'écrit aucun coût en dur. Les utilisateurs ne voient que des crédits (jamais de dollars ni de tokens).

```jsonc
// GET /clipper/costs?clips=4&subtitled_clips=2
{ "unit": "credits",
  "actions": {
    "analysis":           { "credits": 2, "label": "Analyse IA d'une vidéo",      "per": "minute",         "charged": true  },
    "render":             { "credits": 0, "label": "Rendu d'une vidéo",           "per": "render",         "charged": false },
    "subtitles_per_clip": { "credits": 0, "label": "Sous-titres d'un clip",       "per": "subtitled_clip", "charged": false },
    "download":           { "credits": 0, "label": "Téléchargement d'une vidéo",  "per": "download",       "charged": false } },
  "render_quote": { "clips": 4, "subtitled_clips": 2, "credits": 0,
                    "breakdown": [ { "action": "render", "quantity": 1, "credits": 0 },
                                   { "action": "subtitles_per_clip", "quantity": 2, "credits": 0 } ] } }
```

- `charged` : l'action débite-t-elle des crédits ? Seule l'analyse IA en débite ; rendus, sous-titres et
  téléchargements sont gratuits (ils ont des limites, pas de coût). Voir « Analyse : crédits à la minute » plus bas.
- `render_quote` (avec `clips`, et `subtitled_clips` ≤ `clips`) chiffre un rendu précis ; il vaut
  `render + subtitles_per_clip × subtitled_clips`.
- Les valeurs viennent des réglages admin `credit_cost_analysis`, `credit_cost_render`,
  `credit_cost_subtitles_per_clip`, `credit_cost_download`. Ils sont **en lecture seule** (`active: false` dans
  `GET /admin/settings`) : le tarif se règle par l'environnement, pour ne jamais afficher un coût différent de celui
  qui est débité. `credit_cost_analysis` est un prix **par minute** (défaut 2, `CLIPPER_ANALYSIS_CREDITS_PER_MINUTE`).
  Le même tarif sert à `GET /montage/config` (`analysis.credits_per_minute`) et aux confirmations de projet.

### Analyse : crédits à la minute

- **Règle** : 2 crédits par minute de vidéo analysée, **arrondie à la minute supérieure** (34 min 01 s = 35 min =
  70 crédits). La durée comptée est celle de la plage demandée (`end - start`), sinon celle de la vidéo ; 1 h au plus
  (`CLIPPER_MAX_ANALYSIS_SECONDS`), soit 120 crédits au maximum.
- **Annoncer avant de lancer** : `GET /clipper/costs/analysis?seconds=2040` (public) →
  `{seconds, minutes, credits_per_minute, credits}` (`{2040, 34, 2, 68}`). C'est la fonction même qui fixe le prix
  au lancement : le coût affiché est le coût débité. Au-delà d'1 h : `400 VIDEO_TOO_LONG` (`max_seconds`).
- **Au lancement** (`POST /clipper/sources`) : le prix de CETTE analyse est calculé et gardé sur la source
  (`orphee_clipper_sources.analysis_credits`) ; solde insuffisant (quota du mois + bonus) :
  `402 INSUFFICIENT_CREDITS {cost, balance}`, sans rien écrire.
- **Débit** : seulement si l'analyse réussit **et** propose des moments (sans moment, ou en échec : rien). Le prix gardé
  est débité tel quel, **quota du mois d'abord, puis bonus** (une analyse peut prendre aux deux), une seule fois par
  source même si la tâche repart. Une source plus ancienne que la migration 96 vaut 1 crédit.
- **Aucun compte n'a été converti** : `clipper_monthly_quota` et `clipper_bonus_credits` gardent leurs nombres, qui
  comptent désormais des crédits (avant : des analyses, à 1 crédit chacune).
- `GET /clipper/credits` : `quota`, `bonus`, `remaining` en crédits ; `credits_used_this_period` en plus.
- Les confirmations de projet (`analysis_outdated.credits`) chiffrent la nouvelle analyse sur la plage voulue.

## Textes de publication

Titre, description et hashtags proposés par l'IA pour chaque clip, dans la **langue de
publication** choisie (celle des sous-titres), modifiables par l'utilisateur **sans toucher
à la proposition IA** : les deux sont gardés. Migration : `83_orphee_publication_edits.sql`.

- **Proposition** : description de 2 à 4 phrases (1 500 caractères maximum, sans hashtag ni
  lien), 3 à 8 hashtags. Les crédits ne sont jamais écrits par l'IA : le serveur les ajoute.
- **Texte à copier** (`description_with_hashtags`) : description, puis hashtags, puis les
  **crédits de la source en dernier** (`Source : Chaîne — lien`, libellé dans la langue de
  publication). L'ensemble tient dans **2 200 caractères** ; une description trop longue est
  coupée proprement (fin de phrase ou de mot, « … »), les crédits restent toujours entiers.

| Route | Rôle |
|---|---|
| `GET /clipper/moments/{moment_id}/publication?language=` | `original` (proposition IA), `current` (version modifiée si elle existe, sinon la proposition), `edited`, `credits`, `description_with_hashtags`, `length`, `limits`. Une langue différente de celle de l'audio déclenche une traduction (mise en cache). |
| `PUT /clipper/moments/{moment_id}/publication` | `{language?, title?, description?, hashtags?}` : champs envoyés seulement. Renvoie la même vue. |
| `DELETE /clipper/moments/{moment_id}/publication?language=` | Revient à la proposition IA. |

```jsonc
// PUT /clipper/moments/{id}/publication
{ "language": "en", "title": "He clutched it", "hashtags": ["#clutch", "#valorant", "#fps"] }
// → 200
{ "moment_id": "…", "language": "en",
  "original": { "title": "…", "description": "…", "hashtags": ["#ia", "#clip", "#valo"] },
  "current":  { "title": "He clutched it", "description": "…", "hashtags": ["#clutch", "#valorant", "#fps"] },
  "edited": true, "edited_at": "2026-11-22T10:00:00Z",
  "credits": [{ "channel": "Zerator", "url": "https://www.youtube.com/watch?v=…" }],
  "credits_text": "Source: Zerator — https://www.youtube.com/watch?v=…",
  "description_with_hashtags": "…\n\n#clutch #valorant #fps\n\nSource: Zerator — https://…",
  "length": 412, "truncated": false,
  "limits": { "max_description_length": 2200, "min_hashtags": 3, "max_hashtags": 8, "max_title_length": 100 } }
```

- `language` = la langue des sous-titres du rendu (absent = pas de sous-titres / langue d'origine) :
  une modification ne vaut que pour cette langue. Le rendu et « Mes vidéos » (`publication`) reprennent
  la version modifiée ; le titre affiché **dans** la vidéo (`{{title}}`) reste la proposition.
- Chaque sauvegarde ajoute une version (l'historique est conservé) ; « revenir à la proposition »
  ajoute une version `reverted`, rien n'est effacé.
- `422 PUBLICATION_INVALID` (`errors: [{path, message}]`) : titre vide ou > 100 caractères, hashtag
  avec espace ou > 100 caractères, plus de 8 hashtags, ou texte complet > 2 200 caractères (le message dit
  combien retirer). Un contenu d'un autre compte renvoie `404`.

## Recherche YouTube

`GET /youtube/search` (JWT) : résultats paginés avec cache, ou métadonnées d'un lien collé.
Migration : `82_orphee_youtube_search.sql`.

| Paramètre | Rôle |
|---|---|
| `q` | mots-clés, **ou un lien** YouTube / Twitch / TikTok (avec ou sans `https://`) |
| `page` | 1 par défaut ; « Voir plus de résultats » = page suivante |
| `page_size` | 1 à 25 (défaut 10) |

```jsonc
// GET /youtube/search?q=valorant clutch
{ "mode": "search", "query": "valorant clutch", "page": 1, "page_size": 10, "has_more": true,
  "cached": false, "stale": false, "fetched_at": "2026-11-22T10:00:00Z",
  "items": [ { "id": "dQw4w9WgXcQ", "title": "…", "channel": "Zerator", "duration_seconds": 612,
               "view_count": 120000, "published_at": null,
               "thumbnail_url": "https://i.ytimg.com/vi/…/hqdefault.jpg",
               "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ", "platform": "youtube" } ] }

// GET /youtube/search?q=https://www.twitch.tv/videos/123   (lien collé : aucune recherche)
{ "mode": "link", "page": 1, "page_size": 1, "has_more": false,
  "items": [ { "id": "123", "title": "…", "channel": "…", "duration_seconds": 4000, "platform": "twitch",
               "url": "https://www.twitch.tv/videos/123", "requires_range": true, … } ] }
```

- **Cache** : clé = requête normalisée (minuscules, espaces réduits), durée de vie réglable
  par l'admin (`youtube_search_cache_ttl_hours`, 24 h par défaut). Une page en cache ne coûte
  rien ; « Voir plus » ne cherche que ce qui manque. `cached: true` = servi sans appel YouTube.
- **`published_at`** : donnée par yt-dlp quand YouTube la fournit dans la liste ; `null` sinon
  (jamais inventée).
- **Limite** : `youtube_search_user_limit_per_hour` (30 par défaut, 0 = illimité, admins exemptés)
  recherches *réelles* par heure ; le cache et les liens collés ne comptent pas →
  `429 SEARCH_LIMIT_REACHED` avec `retry_after_seconds` (et l'en-tête `Retry-After`).
- **Pi hors ligne** : `503 SEARCH_UNAVAILABLE` immédiat (`retry_after_seconds`), sans relancer yt-dlp
  en rafale (pause après un échec de connexion, et disjoncteur du Pi partagé avec les
  téléchargements). Si une réponse en cache existe, même périmée, elle est servie avec
  `stale: true` plutôt qu'une erreur. L'action proposée est de coller directement le lien.
- **Lien d'un autre site** : `422 SOURCE_UNSUPPORTED` ; vidéo privée, live… : les codes habituels
  (`error_catalogue.md`).
- **Changement de forme** : l'ancienne réponse (tableau « façon Invidious » : `videoId`,
  `author`, `lengthSeconds`, `viewCountText`) est remplacée par l'objet ci-dessus.

## Réglages de l'utilisateur

Filigrane par défaut (réutilisé à chaque nouveau montage) et thème. Migration :
`81_orphee_user_settings.sql` (retour arrière : `athena/initdb_down/`).

| Route | Rôle |
|---|---|
| `GET /me/settings` | `{watermark: {text, color, opacity_pct, customized}, theme, updated_at}` |
| `PATCH /me/settings` | Sauvegarde partielle et idempotente. |

```jsonc
// GET /me/settings, avant toute sauvegarde (compte « alice »)
{ "watermark": { "text": "@alice", "color": "0xFFFFFF", "opacity_pct": 70.0, "customized": false },
  "theme": "dark", "updated_at": null }

// PATCH /me/settings
{ "watermark": { "text": "@ma_chaine", "opacity_pct": 40 }, "theme": "light" }
```

- **Filigrane** : initialisé avec le `@` du compte (`@` + nom d'utilisateur), blanc,
  opacité 70 %. `PATCH` n'écrase que les champs envoyés (`text` 1 à 100 caractères,
  `color` `0xRRGGBB`, `opacity_pct` 0 à 100) ; `"watermark": null` revient au `@` du
  compte. Le front le copie dans `scene.watermark` (avec `enabled`) à chaque nouveau
  montage ; il est aussi renvoyé dans `GET /montage/config` → `user_settings`.
- **Thème** : `dark` (défaut) ou `light`.
- Chaque modification archive l'état précédent (`orphee_user_settings_history`) ;
  une sauvegarde identique n'écrit rien.

## Liens profonds

Définis uniquement dans `app/deeplinks.py` (base `APP_URL`, défaut
`https://vexia.studio`) ; utilisés par les mails, `/tracking/active`, les
vidéos et les partages :

| Lien | Page |
|---|---|
| `{APP_URL}/studio/{project_id}?step=selection` | reprendre un projet à une étape |
| `{APP_URL}/library/{video_id}` | une vidéo de la Bibliothèque |
| `{APP_URL}/library` | la Bibliothèque |
| `{APP_URL}/me?tab=preferences` | les réglages des mails (le front ignore encore `tab`) |
| `{APP_URL}/admin/{status,costs,storage}` | les pages d'administration liées par les alertes |
| `{APP_URL}/v/{token}` | page publique d'un partage (appelle `/shared/{token}`) |

## Limites

Variables d'environnement (défaut) :

| Limite | Variable |
|---|---|
| Projets non archivés par compte (500) | `PROJECT_MAX_PER_USER` |
| Sources actives par projet (20) | `PROJECT_MAX_SOURCES` |
| Sélections actives par projet (100) | `PROJECT_MAX_SELECTIONS` |
| Passages par sélection (20) | `PROJECT_MAX_SEGMENTS` |
| Taille d'un état d'étape (64 Ko) | `PROJECT_STATE_MAX_BYTES` |
| Taille d'une scène en cours (512 Ko) | `PROJECT_SCENE_MAX_BYTES` |
| Longueur d'un titre (100) | `PROJECT_TITLE_MAX_LENGTH` |
| Fenêtre « récentes » du suivi (24 h) | `TRACKING_RECENT_HOURS` |
| Tâches renvoyées par le suivi (50) | `TRACKING_ACTIVE_MAX_ITEMS` |
| Vidéos épinglées par compte | réglage admin `storage_max_pinned_videos` (0 = épinglage désactivé) |
| Validité des URLs signées de médias | réglage admin `storage_media_url_ttl_hours` |

## Erreurs

| Code | HTTP | Cas |
|---|---|---|
| `PROJECT_NOT_FOUND` | 404 | projet, source ou sélection inconnu, ou d'un autre compte |
| `PROJECT_INVALID` | 422 | contenu invalide (`errors: [{path, message}]`) |
| `PROJECT_ARCHIVED` | 409 | modification d'un projet archivé |
| `PROJECT_LIMIT_REACHED` | 409 | limite de projets (ou de sources / sélections) atteinte |
| `PROJECT_REVISION_CONFLICT` | 409 | le projet a changé ailleurs (`revision` périmée) |
| `PROJECT_CONFIRMATION_REQUIRED` | 409 | la modification fait perdre quelque chose : confirmer puis renvoyer avec `?confirm=true` (`impacts`, `kept`) |
| `VIDEO_NOT_FOUND` | 404 | vidéo inconnue ou d'un autre compte |
| `VIDEO_NOT_READY` | 409 | action qui demande un fichier présent |
| `PIN_LIMIT_REACHED` | 409 | maximum d'épingles atteint (`limit`, `used`) |
| `SHARE_LINK_INVALID` | 404 | lien de partage inconnu, expiré ou révoqué |
| `SHARE_VIDEO_UNAVAILABLE` | 410 | lien valable, fichier plus disponible |
| `PUBLICATION_INVALID` | 422 | titre, hashtags ou description de publication invalides |
| `SEARCH_LIMIT_REACHED` | 429 | limite horaire de recherches YouTube (`retry_after_seconds`) |
| `SEARCH_UNAVAILABLE` | 503 | recherche YouTube momentanément indisponible (Pi hors ligne) |

## Compléments de la Bibliothèque et des projets

| Élément | Contenu |
|---|---|
| `GET /videos` | `origin` (`clip`, `montage`, `download`), `montage_type` (`compilation`, `ranking` ou `null`), `source` `{title, channel, url}` (`null` pour ce qui n'a jamais été enregistré) ; une miniature du serveur est une adresse **relative signée** |
| `DELETE /videos/{id}` | `{id, removed, freed_bytes}`, **irréversible** (`DELETE /videos/{id}/file` ne libère que le fichier) |
| `GET /projects`, `/projects/recent` | `moments_count`, `clips_count` ; les projets **sans source** sont masqués (`include_empty=true`), rien n'est supprimé |
| `GET /clipper/history?clips=with\|without` | `moments_count`, `clips_count`, `channel_name`, `duration_seconds`, `moment_scores`, `retention_ends_at` (toujours `null`), `files_expire_at` (`null` si les fichiers sont partis) |
| `POST /clipper/sources/{id}/project` | `{project_id, created}`, sans crédit, idempotent ; `404 SOURCE_NOT_FOUND`, `409 SOURCE_NOT_ANALYZED` |
| `prepared_languages` (chaque moment d'une analyse) | langues de sous-titres déjà prêtes pour le **passage par défaut entier** du moment (à la milliseconde) |
| `GET /clipper/sources/{id}/filmstrip` | une planche d'images : `{image_url, columns, rows, frame_width, frame_height, interval_seconds, times, media_expires_at}`, de gauche à droite puis de haut en bas ; `times` en secondes de la vidéo source ; 60 images au plus, espacées d'au moins 1 s. `409 SOURCE_NOT_READY`, `410 SOURCE_FILES_EXPIRED`, `500 FILMSTRIP_FAILED` |
| `GET /shared/{token}` | aussi `owner_username` (`null` si l'identifiant est une adresse mail), `is_owner` (session facultative), `publication` (`null` pour un téléchargement), `media_type`, `quality` |
| `GET /tracking/history?period=all\|today\|week` | 7 jours de réussites et d'échecs, sans les annulations ; `today` part de minuit à Paris, `week` du lundi ; `credits_refunded` seulement pour une analyse en échec ; `video_id` à `null` pour une vidéo retirée |
| `queue.previous_title` | uniquement pour une tâche **du même compte** (la file est commune : la position compte tout le monde) |
| Rendu en file ou en cours | `data.thumbnail_url` : image de la source du premier extrait, ou `null` |

`GET /montage/config` donne aussi `montage_rules`, `supported_sources` (sites mis en avant, voir [telechargements.md](telechargements.md)), `download` et `limits.max_clips` (10). Un
classement de moins de 3 extraits est refusé **au lancement** (`422 SCENE_INVALID`), pas à la validation ni à
l'enregistrement. `GET /clipper/costs` est public.
