# Stockage des fichiers — inventaire, arborescence, rétention

> Principe directeur : **les données sont éternelles, les fichiers sont jetables.**
> En base, rien de ce qui appartient à un compte n'est supprimé avant le compte (analyses Gemini, moments, timecodes, URL,
> transcriptions, traductions, scènes, métadonnées des rendus). Seules des **traces** techniques vieillissent, au bout de
> 6 mois : voir [conservation.md](conservation.md). Les fichiers vidéo sont des **caches** qui expirent ;
> tout fichier supprimé peut être recréé (retéléchargement, nouveau rendu depuis la scène sauvegardée).
> Supprimer un fichier **marque la ligne** (date + raison), il ne supprime jamais la ligne.

Tout le code de stockage vit dans `app/storage/` : c'est le seul endroit qui construit un chemin,
mesure une taille ou supprime un fichier. Pour ranger un jour les rendus sur un stockage objet
compatible S3 (OVH Object Storage), seul ce paquet change.

## 1. Arborescence

```
/storage/                                   (volume Docker orphee-storage, partagé api + worker)
├── sources/{source_id}/                    une analyse clipper
│   ├── proxy.mp4                           720p, lecteur des moments / cadrage / aperçu   (cache)
│   ├── audio.mp3                           audio mono, transcription par extrait          (cache)
│   ├── lowres.mp4                          360p envoyé à Gemini (supprimé dès l'analyse finie)
│   └── thumbnails/content_{i}.jpg          miniatures des moments (≈ 0,1 Mo l'une)
├── renders/{render_id}/                    un rendu final (« Mes vidéos »)
│   ├── final.mp4
│   └── thumbnail.jpg
├── tmp/{task_id}/                          intermédiaires d'une tâche (une tâche = un dossier)
│   ├── source.mp4                          analyse : téléchargement de repli TRANSITOIRE
│   ├── clips/ segments/ overlays/ subtitles.ass   rendu : préparation
│   └── final.mp4                           rendu en cours d'encodage (renommé vers renders/ à la fin)
├── jobs/{user_id}/{job_id}/                anciens « jobs » (compilations, téléchargements simples)
├── logs/                                   api.log, worker.log (rotation, tailles bornées)
└── clipper_test_results/                   sorties JSON des scripts de test réel (dev)
```

Les fichiers à la racine de `/storage` (`cookies.txt`, `cookies/`, `tokens/`, `users.json`,
`test_tv.mp4`) ne sont **pas** écrits par Orphée actuel : le nettoyeur ne les touche jamais
(il ne regarde que `sources/`, `renders/` et `tmp/`).

Tous les chemins sont construits par `app/storage/paths.py` ; un identifiant ne peut jamais en
sortir (`..`, séparateurs refusés). `STORAGE_BASE` (défaut `/storage`) est la racine ;
`STORAGE_ROOT` (défaut `{STORAGE_BASE}/jobs`) reste la racine des anciens jobs.

## 2. Inventaire — qui écrit quoi

| Fichier | Écrit par | Lu par | Taille typique (mesurée) |
|---|---|---|---|
| `sources/*/lowres.mp4` (360p) | `clipper_pipeline` (téléchargement natif 360p, ou réencodage) | Gemini (tranches), étape `verify` | **≈ 3,7 Mo/min** (125 Mo pour 34 min) |
| `sources/*/audio.mp3` | `clipper_pipeline` (extraction) | Whisper (transcription complète), transcription par extrait | **≈ 0,24 Mo/min** (8 Mo pour 34 min) |
| `sources/*/proxy.mp4` (720p) | `clipper_pipeline` (téléchargement natif 720p, faststart) | lecteur des moments, cadrage, aperçu, miniatures | **≈ 8,7 Mo/min** (295 Mo pour 34 min) |
| `sources/*/thumbnails/*.jpg` | `clipper_pipeline` (étape `thumbnails`, lues depuis le proxy) | `GET /clipper/moments/{id}/thumbnail` | ≈ 0,1 Mo |
| `tmp/{task}/source.mp4` | `clipper_pipeline`, **repli seulement** (cf. §3) | l'analyse elle-même | jusqu'à ≈ 26 Mo/min en 1080p ; supprimé en fin d'analyse |
| `tmp/{task}/clips|segments|overlays|subtitles.ass` | `montage/render_job.py`, `source_prep.py`, `subtitles.py` | le rendu ffmpeg | segments 1080p ≈ 26 Mo/min d'extrait |
| `renders/{id}/final.mp4` + `thumbnail.jpg` | `montage/render_job.py` | « Mes vidéos » (lecture, téléchargement, lien de partage) | **≈ 46-53 Mo/min** en 1080×1920 |
| `jobs/{user}/{job}/final.mp4` | `services/download_pipeline.py` (téléchargements) | `GET /jobs/{id}/file` | variable (537 Mo pour 1 h 56 min en dev) |
| `logs/*.log` | `log_setup.py` | admin | ≤ 10 Mo × (1 + 5 archives) × 2 rôles |

Avant la refonte, s'y ajoutait `sources/*/raw.mp4` (**brut 1080p, ≈ 26 Mo/min**, 8 Go en dev pour
14 sources) et, pour les rendus, `subtitles.ass` + intermédiaires laissés à côté du `final.mp4`.

## 3. Le brut 1080p n'est plus téléchargé par l'analyse

Constat avant : l'analyse téléchargeait 3 variantes en parallèle sur YouTube — **brut 1080p** (critique),
360p (Gemini), 720p (proxy) — et conservait le brut pour le montage. Or le rendu retélécharge de toute
façon seulement les segments utiles en 1080p (`source_prep.py`) : le brut n'était donc qu'un doublon
coûteux (≈ 575 Mo en moyenne par source, jusqu'à 881 Mo).

Maintenant :

- **YouTube** : seulement le 360p et le 720p natifs, en parallèle. Aucun 1080p.
- **Repli** : si YouTube ne propose pas l'un des deux formats pour cette vidéo (ex. vidéo verticale :
  `height<=720` n'en retient aucun), un téléchargement 1080p max **transitoire** démarre dans
  `tmp/{task_id}/source.mp4`, la variante manquante en est dérivée localement, puis tout le dossier
  temporaire est supprimé en fin d'exécution (succès comme échec).
- **Autres plateformes** (TikTok, Instagram, Twitch…, sans variantes natives) : un téléchargement unique
  transitoire dans `tmp/`, dont dérivent 360p, audio et proxy, supprimé dans la foulée. Ces plateformes
  proposent des extraits courts.
- Le montage ne réutilise plus de « brut local » (`_local_raw` supprimé) ; l'aperçu lit le proxy 720p.
- L'avertissement « vidéo source en {n}p » (qui portait sur le brut) est supprimé : la qualité du 1080p
  est connue au rendu, où le planner signale déjà un agrandissement.
- Reprise : l'étape `download` est « faite » quand le 360p, l'audio **et** le proxy sont présents et
  valides (ffprobe) ; sinon elle repart, sans jamais rappeler Gemini/Whisper.

## 4. Mesures réelles (calibrage des estimations, étapes 3 et 4)

Rendus de test réels en dev (1080×1920, 30 fps, sous-titres compris) :

| Durée | Taille | Débit |
|---|---|---|
| 45,5 s | 34,3 – 34,8 Mo (10 rendus) | 0,76 Mo/s = **45,6 Mo/min** |
| 75,5 s | 44,4 / 66,4 / 66,5 Mo | 0,59 – 0,88 Mo/s = **35 – 53 Mo/min** |

Donc **une minute de rendu 1080×1920 ≈ 46 à 53 Mo** : coefficient de réservation `55 Mo/min`
(`STORAGE_MB_PER_MIN_RENDER`), arrondi au-dessus. Pour 2 Go de quota ≈ 40 minutes de vidéo rendue.

Sources de dev (14 analyses) : proxy 720p **8,7 Mo/min** (valeur retenue 12, marge pour les encodages
plus lourds : une source a produit 1,8 Go pour 34 min), 360p **3,7 Mo/min** (retenu 5), audio
**0,24 Mo/min** (retenu 0,5), brut 1080p **25,9 Mo/min** (retenu 30, segments de rendu).

## 5. Migration des fichiers existants (dev)

`orphee/scripts/migrate_storage_layout.py` — idempotent, rejouable, avec `--dry-run` :

```
docker exec -it olympe-orphee python3 scripts/migrate_storage_layout.py --dry-run
docker exec -it olympe-orphee python3 scripts/migrate_storage_layout.py            # déplace + met la base à jour
docker exec -it olympe-orphee python3 scripts/migrate_storage_layout.py --drop-raw # supprime aussi les raw.mp4 obsolètes
```

Il range `{jobs}/{user}/clipper/{source}` → `sources/{source}` et `{jobs}/{user}/montage/{render}` →
`renders/{render}` (les intermédiaires de rendu et les `_dl_*` interrompus sont supprimés), remet
`raw_path` à NULL et aligne `proxy_path`, `lowres_path`, `audio_path`, `thumbnail_path` et
`output_path` en base. Aucune ligne n'est supprimée.

## 6. Rétention et nettoyage automatique

| Quoi | Durée (réglable) | Réglage admin | Détail |
|---|---|---|---|
| **360p** (Gemini) | dès l'analyse terminée | — | supprimé en fin d'analyse ; un `/retry` qui en a besoin le régénère |
| **Proxy 720p + audio** de la source | **48 h après le dernier accès** | `storage_source_files_ttl_hours` | `last_accessed_at` mis à jour à chaque lecture via l'API (lecteur `GET /clipper/sources/{id}/proxy`, vue source/historique, transcription d'extrait, aperçu en direct) |
| **Intermédiaires** (analyse, rendu : clips, segments, ASS) | supprimés dès la réussite ; **48 h** en cas d'échec ou d'annulation (reprise) | `storage_failed_intermediate_ttl_hours` | dossier `tmp/{task_id}/` |
| **Rendus finaux** (clips, montages) | **30 jours** après la fin du rendu | `storage_render_ttl_days` | seul `final.mp4` est supprimé, la miniature reste |
| **Téléchargements** | **48 h** après la fin du téléchargement | `storage_download_ttl_days` (2) | voir §12, dont les téléchargements antérieurs à la règle |
| **Mail d'expiration** (rendus seulement) | **2 jours avant** | `storage_render_expiry_notice_days` (0 = aucun) | un mail par utilisateur et par passage, chaque rendu n'est annoncé qu'**une fois**. **Aucun préavis pour un téléchargement** |
| **Orphelins** (dossier sans tâche / sans ligne en base) | 24 h sans écriture | `storage_orphan_grace_hours` | `tmp/`, `sources/`, `renders/` seulement |
| **Caches en base** (transcriptions, traductions, Gemini) | jamais | — | |

Miniatures de moments : gardées tant que la source existe (≈ 0,1 Mo l'une, non recréables sans retélécharger).

**Ce qui n'est jamais supprimé par le nettoyeur** : un fichier lié à une tâche en cours (en file, prise, active : une
source avec une tâche sur elle ou sur un de ses contenus, un dossier `tmp/` d'une tâche non terminée), un rendu lu
par l'utilisateur dans les 15 dernières minutes, une ligne en base, un fichier hors de `sources/`, `renders/`, `tmp/`.

**Nettoyeur périodique** (`app/storage/cleaner.py`, dans le worker, toutes les 15 min) : un seul actif à la fois
(verrou consultatif PostgreSQL `pg_try_advisory_lock`, connexion dédiée avec keepalive : si le worker meurt, le verrou
tombe). Chaque suppression est journalisée dans `worker.log` : `[storage] supprimé <chemin> (<n> octets) — <raison>`.
Une suppression incomplète ne marque jamais la ligne en base (le passage suivant retente).

### Source expirée : retour automatique

Quand le front ouvre une source dont `files_state` vaut `expired` : `POST /clipper/sources/{id}/prepare` → met une tâche
`clipper_source_restore` en file (retéléchargement du proxy 720p + extraction audio, **sans rappeler Gemini ni Whisper,
sans coût**, sans toucher au statut de l'analyse). Suivi : `GET /tracking/source_files/{id}` (+ `/stream`) :
`preparing` (« Préparation de la vidéo… ») → `ready`. La transcription d'extrait n'attend pas la restauration : elle
prend l'audio local, puis le proxy local, puis **télécharge le seul segment audio** nécessaire.

## 7. Réservation d'espace et seuils (`app/storage/reservations.py`)

- Chaque tâche **estime** l'espace nécessaire (Mo/min mesurés × durée × facteur de travail 1,5, minimum 20 Mo) et le
  **réserve** dans `orphee_storage_reservations` avant de démarrer : analyse, restauration, rendu (vidéo finale +
  segments 1080p), transcription d'extrait, téléchargement simple.
- `disponible = espace libre du disque − réservations en cours − marge de sécurité (3 Go)`. Calcul et insertion sous
  un verrou consultatif transactionnel : deux tâches ne réservent jamais la même place.
- Espace insuffisant → la tâche est **remise en file sans consommer de tentative** (`TaskRequeueWithoutAttempt`, 60 s).
- Libération : fin de tâche (succès, échec, remise en file : gestionnaire de contexte) ; le **reaper** libère celles des
  tâches mortes (tâche qui n'est plus `leased`/`running`).
- **75 %** (`storage_purge_threshold_percent`) : le nettoyeur purge en avance — proxys/audio non ouverts depuis le plus
  longtemps d'abord, puis rendus les plus anciens (jamais de moins de 24 h, jamais en cours de lecture, jamais lié à une
  tâche en cours), jusqu'à repasser 2 points sous le seuil.
- **85 %** (`storage_block_threshold_percent`) : aucune nouvelle tâche ne démarre (les tâches en cours vont au bout),
  **une** alerte mail admin par fenêtre de 6 h (dédupliquée en base).
- La réservation compte l'espace attendu EN PLUS de ce que la tâche a déjà écrit (le disque libre le reflète
  déjà) : volontairement prudent.

## 8. Quota par utilisateur et limite de rendus (`app/storage/quota.py`)

- **Quota** : 2 Go par défaut (`storage_user_quota_gb`, 0 = pas de quota), surcharge par utilisateur
  (`PUT /admin/storage/users/{id}/limits`). **Ne bloque jamais un rendu.**
- À la **clôture d'un lot** de rendus : si l'utilisateur dépasse son quota, ses rendus les **plus anciens** perdent leur
  fichier (`file_status = evicted`, « retirée du serveur ») jusqu'à repasser sous le quota. Jamais un rendu de moins de
  24 h, jamais un rendu lu à l'instant, jamais un rendu du lot qui vient de se terminer ; si ça ne suffit pas le
  dépassement est toléré. **Les vidéos épinglées ne sont pas épargnées** (décision du 01/12) : une épingle protège du délai
  de conservation et de la pression disque, pas du quota ; l'éviction suit l'ancienneté seule. **Un seul mail** récapitulatif
  en français par éviction, qui dit combien d'épinglées sont parties. La même règle servira au retour à l'offre Gratuit
  (`quota.evict_for_user`).
- **Limite quotidienne** : `render_daily_limit` (**0 = illimité, défaut**), globale + surcharge par utilisateur
  (0 pour débloquer un compte). Au-delà : `429 RENDER_LIMIT_REACHED` avec `limit`, `used`, `requested`, `resets_at`
  (minuit, heure de Paris). Un lot est accepté ou refusé **en entier**. Rendu seul, lot, relance (`/retry`) et
  `/regenerate` comptent. Comptes admin exemptés.

## 9. Endpoints

### Utilisateur
| Endpoint | Rôle |
|---|---|
| `GET /montage/storage` | mon espace utilisé, mon quota, ma limite du jour, mes épinglées, `retention_days`, `download_retention_days` (la liste : `GET /videos`) |
| `GET /montage/videos` · `GET /montage/videos/{id}` | « Mes vidéos » : `file_status`, `file_status_label`, `file_available`, `can_regenerate`, `expires_at`, `regenerated_render_id` |
| `GET /montage/videos/{id}/file` | `410 VIDEO_FILE_EXPIRED` si le fichier n'existe plus |
| `POST /montage/videos/{id}/regenerate` | relance un rendu depuis la scène sauvegardée (`409` si le fichier est toujours là) |
| `DELETE /montage/videos/{id}/file` | supprime le fichier d'une de mes vidéos (métadonnées et scène conservées) |
| `POST /clipper/sources/{id}/proxy-url` | (JWT) délivre l'**URL signée** du proxy 720p : `{url, expires_at}` |
| `GET /clipper/sources/{id}/proxy?token=…` | proxy 720p pour `<video src>` (Range → 206, met à jour `last_accessed_at`) ; `403` si jeton expiré / d'un autre utilisateur / d'une autre ressource ; `409 SOURCE_FILES_EXPIRED` si expiré |
| `POST /montage/videos/{id}/play-url` | (JWT) URL signée de lecture d'une vidéo, même mécanisme ; `GET /montage/videos/{id}/file?token=…` (Range) |
| `GET /jobs/{id}/download` · `/share-link` | téléchargement simple ; `410 VIDEO_FILE_EXPIRED` si le fichier n'est plus là |
| `POST /jobs/{id}/regenerate` | relance un téléchargement expiré (même URL, même extrait) ; `409` si le fichier est toujours là |
| `POST /clipper/sources/{id}/prepare` | prépare à nouveau la vidéo d'une source expirée |
| `GET /tracking/source_files/{id}[/stream]` | « préparation de la vidéo » |

### Admin (`/admin/storage/…`, 403 pour tout autre)
`GET /stats` (disque, répartition par catégorie, réservations, top 10 utilisateurs et sources) · `GET /reservations` ·
`GET /purges` (journal) · `POST /purge/{proxies|intermediates|expired-renders|user-renders|orphans}` ·
`PUT /users/{id}/limits`. Réglages : `GET/PUT /admin/settings/storage_*` et `render_daily_limit`.

**Purges manuelles** : corps `{"dry_run": true|false}` — **`dry_run` vaut `true` par défaut** (rien n'est supprimé tant
qu'on n'envoie pas `false`) ; la réponse liste ce qui serait/a été supprimé et l'espace libéré. Jamais de suppression
en base, jamais un fichier en cours d'utilisation. Chaque purge **réelle** est écrite dans le journal d'audit des
réglages (`storage_purge:<type>` : qui, périmètre, octets libérés, échecs).

## 10. Ce que le front doit afficher

- **Mes vidéos** : `file_status` ∈ `available` (date `expires_at`, lecture/téléchargement), **`expired`** (« expirée »),
  **`evicted`** (« retirée du serveur »), `deleted` (« supprimée ») → pas de lecture, **bouton « Régénérer »**
  (`can_regenerate`), miniature toujours là. Si `regenerated_render_id` est posé, replier la ligne sur le nouveau rendu.
- **Espace** : barre `used_bytes / quota_bytes` (`GET /montage/storage`), message quand `quota_exceeded`.
- **Source / lecteur** : `files_state` (`ready` | `expired` | `preparing`) sur la vue source et l'historique ; à
  l'ouverture d'une source `expired` appeler `/prepare`, puis suivre `/tracking/source_files/{id}/stream` en affichant
  « **Préparation de la vidéo…** ». Les miniatures restent affichées pendant ce temps.
- **Limite** : erreur `RENDER_LIMIT_REACHED` → afficher `message` et l'heure de remise à zéro (`resets_at`).
- Les consommations des autres utilisateurs et les coûts ne sont **jamais** visibles hors admin.

## 11. URLs signées de lecture (`app/media_tokens.py`)

`<video src>` ne peut pas envoyer d'en-tête `Authorization` : le front demande d'abord l'URL signée (JWT), puis la
met telle quelle dans `src` (lecture progressive, seek, pas de blob en mémoire).

- Jeton = `{type: media, sub: utilisateur, kind, res: ressource, tv: token_version, exp}`, signé avec `JWT_SECRET`.
- **Lié à l'utilisateur et à la ressource** : refusé (403) pour une autre vidéo/source, un autre type de ressource, un
  autre compte (admin compris, sauf par les adresses de `/admin/users/{user_id}/…`), un jeton expiré, un JWT de session ou un lien de partage utilisé à sa place.
- **Révocable** : le compte est rechargé à chaque lecture ; un `token_version` changé (déconnexion globale) tue les URLs émises.
- **Durée** : `storage_media_url_ttl_hours` (réglage admin, défaut `MEDIA_URL_TTL_HOURS` = 6 h).
- Le lien de partage par mail (`/share-link`, 48 h, non lié à un compte) reste distinct : il est fait pour être transmis.

## 12. Téléchargements simples : conservés 48 h

Les téléchargements (`orphee_jobs`, `jobs/{user}/{job}/final.mp4`) ont **leur propre durée** ; le reste de leur cycle est
celui des rendus.

| Règle | Rendus | Téléchargements simples |
|---|---|---|
| Expiration du fichier | 30 jours (`storage_render_ttl_days`) | **48 h** (`storage_download_ttl_days` = 2) |
| Mail « bientôt retirée » | oui, 2 jours avant | **non** (le préavis partirait dès la fin du téléchargement) |
| Quota 2 Go | compté, éviction des plus anciens | compté, **évincé avec les rendus**, du plus ancien au plus récent |
| Protections | < 24 h, lu < 15 min, lot qui vient de finir | idem (le téléchargement qui vient de finir est protégé) |
| Épinglé | jamais retiré à l'échéance ni par la pression disque, **mais évincé par le quota** | idem |
| Pression disque 75 % / purges admin | oui | oui (`expired-renders` applique à chacun sa durée) |
| État du fichier | `file_state` available/expired/evicted/deleted | idem, la ligne n'est **jamais** supprimée |
| Régénération | `POST /montage/videos/{id}/regenerate` | `POST /jobs/{id}/regenerate` (URL + extrait conservés : `source_url`, `dl_start_time`, `dl_duration`) |

Le délai de 24 h du quota et de la purge d'urgence ne prolonge rien : il protège contre ces deux retraits **anticipés**.
La durée de conservation, elle, s'applique même réglée sous 24 h.

### Téléchargements antérieurs à la règle

La règle des 48 h ne vaut que pour les téléchargements **terminés après sa mise en service**. Les plus anciens gardent
l'échéance qu'ils avaient, **fin + durée des rendus**, et `expires_at` affiche cette date. Ceux déjà expirés le restent.

- La **mise en service** est enregistrée une seule fois, au premier passage de ce code (nettoyeur du worker au démarrage,
  ou première requête de l'API) : ligne `storage_download_retention_activation` de `orphee_admin_settings`
  (`{since, previous_ttl_days}`). **Aucune migration.** Ce n'est pas un réglage : aucune route ne la liste ni ne la change.
- `previous_ttl_days` est la durée des rendus **telle qu'elle était à ce moment-là** : modifier ensuite l'un ou l'autre
  réglage ne déplace aucun ancien téléchargement.
- Après un **retour en arrière** puis une nouvelle mise en service, la première date reste : les téléchargements faits
  entre-temps seraient comptés à 48 h. Avant de redéployer, supprimer la ligne pour qu'une nouvelle date soit prise :
  `DELETE FROM orphee_admin_settings WHERE setting_key = 'storage_download_retention_activation';`

### Ce que l'API renvoie

Contrat à jour : [`openapi.json`](openapi.json) (les champs ci-dessous sont dans les
descriptions des routes : ces réponses n'ont pas de schéma typé).

- `expires_at` (`/videos` liste et détail, projets, `/admin/users/{id}/videos`) : selon le type ; `null` si épinglé ou
  fichier absent. Il n'est pas enregistré : un changement de réglage le déplace.
- `GET /montage/storage` et `GET /montage/config` (`videos`) : `retention_days` (rendus) et **`download_retention_days`**.
- `POST /admin/storage/purge/expired-renders` : `scope.older_than_days` (rendus) et **`scope.download_older_than_days`**.
- **Liens de partage** (`share.expires_at`, `GET/POST /videos/{id}/share`, `link_expires_at` de `/shared/{token}`) : la
  fin du lien **ou celle du fichier, la première des deux**. `null` seulement pour une vidéo épinglée partagée
  `until_file_expires`. La durée choisie reste enregistrée telle quelle : épingler la vidéo rend au lien sa propre date.

**Aucun fichier n'est retiré à cause d'un NOMBRE de téléchargements** : l'ancienne limite `max_jobs` est supprimée
(la colonne et le champ d'API restent, sans effet). Restent la durée de conservation, le quota d'espace par compte et
les protections disque. Le quota ne retire jamais un fichier pendant ses 24 premières heures, même si le réglage
`storage_eviction_min_age_hours` est plus bas.
Migration : fin de `athena/initdb/78_orphee_storage.sql` (additive ; les lignes existantes restent `available`, `finished_at` repris de `updated_at`).
Les téléchargements faits avant la migration n'ont pas d'URL conservée : leur régénération répond `409` (« relance depuis son lien »).
