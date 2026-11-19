# Rapport — session stockage (2026-11-19)

Principe appliqué : **les données sont éternelles, les fichiers sont jetables.** Aucune ligne n'est jamais supprimée en base ;
un fichier supprimé marque sa ligne (date + raison). Détail complet : `orphee/docs/storage.md`.

## 1. État final

| Étape | Statut |
|---|---|
| 1 — inventaire et organisation | **faite** |
| 2 — rétention et nettoyage automatique | **faite** |
| 3 — réservation d'espace et seuils | **faite** |
| 4 — quota par utilisateur, limite de rendus | **faite** |
| 5 — outils admin | **faite** |

- Suite : **`./orphee/scripts/run_tests.sh` → 1126 réussis, 0 échec** (référence au début : 927 + 2 échecs, voir §6). La suite a été verte à la fin de chaque étape (956 → 1043 → 1072 → 1126).
- **Rebuild de `orphee` et `orphee-worker` fait** (deux fois : la 2e après les derniers correctifs), démarrage vérifié (`/health` ok, worker démarré, nettoyeur actif).
- Le rebuild que tu avais demandé juste avant cette session (`--max-words-per-line`) est inclus dans ces rebuilds. Ma réponse d'alors disait que Docker était indisponible : c'était un `PATH` incomplet de mon shell (`/usr/local/bin` absent), pas un Docker éteint.

## 2. Ce qui a changé

**Module dédié `orphee/app/storage/`** (le seul qui construit un chemin, mesure, supprime ; seule couche à changer pour passer à S3/OVH Object Storage) :
`paths.py` (arborescence) · `fsops.py` (tailles, disque, suppression **journalisée**) · `settings.py` (politique, réglable admin) · `retention.py` · `cleaner.py` · `reservations.py` · `quota.py` · `stats.py`.

Arborescence : `sources/{source_id}/` · `renders/{render_id}/` · `tmp/{task_id}/` · `jobs/{user}/{job}/` (anciens jobs) · `logs/`.

**Brut 1080p** : l'analyse le téléchargeait encore (YouTube : raw + 360p + 720p en parallèle, raw conservé ≈ 575 Mo/source en moyenne). **Supprimé** : seulement 360p et 720p natifs. Repli transitoire dans `tmp/` si une variante native n'existe pas (vidéos verticales, autres plateformes), supprimé en fin d'exécution.

**Mesures réelles** (rendu 1080×1920) : **46 à 53 Mo/min** (10 rendus de 45 s à ≈ 34,5 Mo = 0,76 Mo/s ; 3 de 75 s : 44/66/66 Mo). Proxy 720p 8,7 Mo/min, 360p 3,7, audio 0,24, brut 1080p 25,9.

### Fichiers créés
`athena/initdb/78_orphee_storage.sql` · `app/storage/*` (8 modules) · `app/routers/admin_storage.py` · `app/services/source_audio.py` · `app/services/source_restore.py` · `scripts/migrate_storage_layout.py` · `docs/storage.md` · tests : `test_storage_{paths,migration,retention,retention_db,cleaner,reservations,handlers,quota,renders,source_files,source_audio,admin}.py`, `test_clipper_no_raw_download.py`.

### Fichiers modifiés (principaux)
`config.py`, `main.py`, `worker.py`, `clipper_pipeline.py` (brut supprimé, `download_proxy_720p`, fin d'analyse), `clipper_store.py`, `clipper_task_handler.py` (tâche `clipper_source_restore`), `montage_task_handler.py`, `montage/render_job.py` (intermédiaires dans `tmp/`, rendu final par renommage atomique), `montage/source_prep.py` (plus de brut local), `montage/views.py`, `routers/{clipper,montage_renders,tracking,admin,admin_settings,video}.py`, `services/{yt_dlp,email,clipper_extract_transcribe}.py`, `file_serving.py`, `job_store.py`, `video_download_task_handler.py`, `docker-compose.yml`, `.env.example`, `docs/error_catalogue.md`, `scripts/{montage_test,clipper_test}.py`.

### Migration (une seule, additive) : `78_orphee_storage.sql`
Colonnes ajoutées : `orphee_clipper_sources` (`last_accessed_at`, `purged_reason`, `restore_requested_at`) ; `orphee_montage_renders` (`file_state` + CHECK, `file_deleted_at`, `file_deleted_reason`, `expiry_notice_sent_at`, `last_downloaded_at`) ; `orphee_users` (`storage_quota_bytes`, `render_daily_limit`). Tables : `orphee_storage_reservations`, `orphee_storage_alert_state`. Idempotente (rejouée deux fois). **Appliquée à la base de dev** (`docker exec -i olympe-athena psql … < athena/initdb/78_orphee_storage.sql`) ; **à appliquer de la même façon en prod** avant de déployer.

### Variables et réglages
Nouvelles variables dans `.env.example` (`STORAGE_*`, `RENDER_DAILY_LIMIT`) — `RAW_GRACE_HOURS` / `RAW_RETENTION_DAYS` supprimées (obsolètes). Toutes réglables par l'admin : `GET/PUT /admin/settings/{storage_source_files_ttl_hours, storage_failed_intermediate_ttl_hours, storage_render_ttl_days, storage_render_expiry_notice_days, storage_orphan_grace_hours, storage_safety_margin_gb, storage_purge_threshold_percent, storage_block_threshold_percent, storage_user_quota_gb, storage_eviction_min_age_hours, render_daily_limit, storage_mb_per_min_*, storage_working_factor}`.

### Endpoints
Utilisateur : `GET /montage/storage` · `POST /montage/videos/{id}/regenerate` · `DELETE /montage/videos/{id}/file` · `GET /clipper/sources/{id}/proxy` (Range) · `POST /clipper/sources/{id}/prepare` · `GET /tracking/source_files/{id}[/stream]` ; champs ajoutés à « Mes vidéos » (`file_status`, `file_status_label`, `expires_at`, `can_regenerate`, `regenerated_render_id`) et aux vues source/historique (`files_state`, `files_message`). Codes : `RENDER_LIMIT_REACHED` (429), `VIDEO_FILE_EXPIRED` (410), `SOURCE_FILES_EXPIRED` (409).
Admin : `GET /admin/storage/{stats,reservations,purges}` · `POST /admin/storage/purge/{proxies,intermediates,expired-renders,user-renders,orphans}` · `PUT /admin/storage/users/{id}/limits`.

## 3. Décisions prises seul (à relire)

1. **Le nettoyeur a tourné AVANT la migration des fichiers de dev** (j'avais redémarré les conteneurs d'abord) : il a marqué 2 sources `failed` comme expirées alors que leurs fichiers étaient encore à l'ancien emplacement. Rattrapé : ajout d'une **auto-réparation** (une source marquée supprimée qui a encore des fichiers vidéo sur disque est purgée au passage suivant) ; elle a libéré **3,3 Go**. En prod il n'y a pas de migration de fichiers : sans effet. **Ordre conseillé en dev : migrer les fichiers puis démarrer le worker.**
2. **Aucun endpoint ne servait le proxy 720p** (seulement un booléen `proxy_ready`). J'ai ajouté `GET /clipper/sources/{id}/proxy` (Range, JWT en en-tête — pas de jeton de lien, donc une balise `<video>` devra passer par fetch/blob ou on ajoutera un jeton) : sans lui `last_accessed_at` n'avait pas de point d'accès réel.
3. `purged_at` (existant) = « fichiers vidéo expirés » ; **les miniatures de moments survivent** (≈ 0,1 Mo, non recréables sans retélécharger) → l'endpoint miniature ne teste plus `purged_at`. À l'expiration d'un rendu, **seul `final.mp4` est supprimé**, la miniature reste.
4. Statut « expirée » / « retirée du serveur » = colonne **`file_state`** distincte, `status` reste `done` (la contrainte CHECK de `status` n'est pas touchée : migrations additives). La date d'expiration n'est **pas stockée** (`finished_at` + durée courante) : changer la durée s'applique à tout.
5. **Éviction du quota à la clôture du lot** (une passe, un mail) et non à chaque rendu : un lot de 20 ne produirait pas 20 mails. Le rendu qui vient de finir (et son lot) est protégé, en plus de la règle des 24 h.
6. **Mail d'expiration** : un mail **par utilisateur et par passage** listant ses vidéos ; chaque vidéo n'est annoncée qu'une fois (marquée avant l'envoi). Si l'envoi échoue, il n'est pas retenté.
7. **Purges admin : `dry_run` vaut `true` par défaut** (il faut envoyer `false` pour supprimer). Le journal d'audit n'admet que `set`/`rollback` (contrainte existante, migrations additives) : une purge y est écrite avec `action='set'`, clé `storage_purge:<type>`, valeur JSON (périmètre, octets libérés, échecs). Seules les purges **réelles** sont journalisées.
8. **Limite quotidienne** : jour = minuit→minuit **heure de Paris** ; comptes **admin exemptés** ; compte tous les rendus créés (échecs et annulations compris, anti-boucle) ; `/retry` et `/regenerate` comptent.
9. **Purge d'urgence (75 %)** : ne touche jamais un rendu de moins de 24 h (même règle que l'éviction), vise 2 points **sous** le seuil pour ne pas recommencer au passage suivant.
10. **Réservation** : `fichiers déjà écrits` + réservation se cumulent (prudent). Tâches réservantes : analyse, restauration, rendu, transcription d'extrait, téléchargement simple. Sans bail (usage direct/tests) : aucune réservation.
11. **Plateformes sans variantes natives** (TikTok/Instagram/Twitch) : un téléchargement 1080p **transitoire** subsiste (extraits courts) — je ne l'ai pas supprimé car 720p plafonnerait les vidéos verticales à une résolution non conforme (`height<=720` ne retient rien en vertical).
12. Un `/retry` qui a besoin du 360p (supprimé en fin d'analyse) le **régénère** avec l'avertissement existant « fichier manquant : régénéré automatiquement ».
13. Les **anciens jobs** (`jobs/{user}/{job}`) restent à leur place (chemin via le module) et ne sont soumis à aucune expiration automatique (hors périmètre « Mes vidéos ») : 1,1 Go en dev.
14. `delete_user` supprime maintenant les fichiers sources/rendus de l'utilisateur avant la cascade SQL (avant : seulement `jobs/{user}`).
15. Avertissement « vidéo source en {n}p » supprimé (il portait sur le brut ; le planner signale déjà un agrandissement au rendu).
16. `serve_video` repliait mal les titres accentués dans `Content-Disposition` (en-tête latin-1) : nom replié en ASCII, titre complet dans `X-Job-Title`. Découvert par un test de la session.

## 4. Points d'attention

- **Mon option `--max-words-per-line` (début de session) avait cassé 2 tests** (`test_montage_script`) : je ne les avais pas lancés. Corrigés, + 5 tests ajoutés.
- Les tests d'intégration **PostgreSQL réel** (`test_storage_retention_db`, `_quota`, `_reservations`, `_cleaner` pour le verrou) créent leurs propres lignes (utilisateur supprimé en fin de test) et ne purgent que leurs identifiants ; ils ne marquent jamais de vraies lignes de dev.
- `run_tests.sh` exécute le code **de l'image** : il faut rebuild avant de lancer la suite (c'est ce que j'ai fait).
- Stats `GET /admin/storage/stats` : parcourt le disque (`os.walk`), à garder pour un usage admin ponctuel.
- Anciennes sources de dev : 7 sources déjà purgées gardent d'anciens chemins en base (fichiers disparus depuis longtemps) — sans effet (`purged_at` fait foi). 11 Go de `sources/` (dont les `raw.mp4`) partiront à l'expiration de 48 h ou par `POST /admin/storage/purge/proxies`.

## 5. Tests manuels à faire (commandes exactes)

```bash
export PATH=/usr/local/bin:$PATH   # Docker n'est pas dans le PATH de certains shells
# 0. santé
curl -s localhost:8001/health
# 1. migration de fichiers (dev) : déjà faite ; rejouable et sans effet
docker exec olympe-orphee python3 scripts/migrate_storage_layout.py --dry-run
# 2. connexion admin puis, avec le jeton $T :
curl -s -H "Authorization: Bearer $T" localhost:8001/admin/storage/stats | python3 -m json.tool
curl -s -X POST -H "Authorization: Bearer $T" -H 'content-type: application/json' -d '{}' localhost:8001/admin/storage/purge/proxies          # simulation
curl -s -X POST -H "Authorization: Bearer $T" -H 'content-type: application/json' -d '{"dry_run":false}' localhost:8001/admin/storage/purge/orphans
# 3. expiration d'une source puis retour automatique
curl -s -X PUT -H "Authorization: Bearer $T" -H 'content-type: application/json' -d '{"value":0.01}' localhost:8001/admin/settings/storage_source_files_ttl_hours   # ≈ 36 s
docker logs -f olympe-orphee-worker | grep '\[storage\]'      # le nettoyeur tourne toutes les 15 min (STORAGE_CLEANER_INTERVAL_SECONDS)
curl -s -X POST -H "Authorization: Bearer $T" localhost:8001/clipper/sources/<SOURCE_ID>/prepare
curl -s -H "Authorization: Bearer $T" localhost:8001/tracking/source_files/<SOURCE_ID>
#    (remettre le réglage à 48 ensuite)
# 4. quota / limite
curl -s -X PUT -H "Authorization: Bearer $T" -H 'content-type: application/json' -d '{"storage_quota_gb":0.05,"render_daily_limit":2}' localhost:8001/admin/storage/users/<USER_ID>/limits
curl -s -H "Authorization: Bearer $U" localhost:8001/montage/storage | python3 -m json.tool
# 5. suite complète
./orphee/scripts/run_tests.sh -q
```

Pour un VRAI test de bout en bout du seuil disque : le disque de dev est à 47 % (59 Go) ; abaisser `storage_purge_threshold_percent` à 40 déclenche la purge anticipée au prochain passage, et `storage_block_threshold_percent` à 45 fait attendre les nouvelles tâches (message « Espace disque insuffisant »).

## 6. Suite de tests

Référence de début : 927 réussis + 2 échecs (que j'avais causés, voir §4). Fin : **1126 réussis, 0 échec** via `run_tests.sh`. Tests supprimés car obsolètes (comportement volontairement changé) : `_local_raw` (2), « source purgée refusée » et « aucun fichier local = échec » (remplacés par le téléchargement du segment audio), « miniature d'une source purgée = 404 » (remplacé : elle est servie).

## 7. Messages de commit proposés (anglais, Conventional Commits)

```
fix(montage): add max-words-per-line to montage_test script tests

feat(storage): add storage package with centralized paths and logged deletions
feat(storage): move sources, renders and temp files to a centralized layout
refactor(clipper): stop downloading the 1080p raw during analysis
chore(storage): add idempotent script to migrate existing files to the new layout

feat(storage): add retention policy and periodic cleaner with advisory lock
feat(clipper): restore expired source files through the queue without paid calls
feat(clipper): download only the needed audio segment to transcribe an extract
feat(montage): expose file status, expiry and regenerate for expired videos

feat(storage): reserve disk space per task and block new tasks near full disk
feat(storage): purge expirable files early when the disk reaches the purge threshold

feat(storage): add per-user quota with eviction of the oldest renders
feat(montage): add optional daily render limit with all-or-nothing batches

feat(admin): add storage stats, dry-run purges and per-user limits
docs(storage): document inventory, retention, reservations, quotas and endpoints
```
(Migration : `athena/initdb/78_orphee_storage.sql`, à inclure dans le commit « feat(storage): add retention policy… » ou à part : `feat(db): add storage retention, reservations and quota columns`.)
