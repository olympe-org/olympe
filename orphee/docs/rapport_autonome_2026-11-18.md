# Rapport de session autonome — 2026-11-18

Session longue, sans interruption, sur la liste de tâches du brief
"travail autonome" (Tâche 0 à 8). Respect des 11 règles absolues du brief
tout du long : aucune commande payante exécutée, aucune connexion Atlas/Pi/
déploiement, migrations purement additives, aucune donnée utilisateur
supprimée, aucune commande Docker destructrice, `.env` jamais lu, aucun
coût/token exposé à un non-admin (avec test de visibilité dédié), aucune
commande git modifiant l'état du repo, suite de tests maintenue au vert
après chaque tâche.

**État global : Tâches 0 à 5 terminées (code + tests + suite verte).
Tâches 6, 7, 8 non commencées** (reconnaissance faite pour la 7, voir
section dédiée) — raisons détaillées dans "Ce qui n'a pas été fait".

---

## Tâche 0 — Vérification de l'arrêt propre

Terminée avant le lancement de la liste autonome (cf. message précédent).
Vérifié sans rien modifier : les logs `/storage/logs/` sont bien vidés sur
le disque avant `os._exit(0)` (écriture ligne-bufferisée + flush explicite
dans `worker.py`), et les connexions DB (bail + son heartbeat) sont
fermées proprement (`LeaseHeartbeat.stop()` rejoint son thread avec
timeout). Test ajouté : `test_task0_shutdown_verification.py`.

## Tâche 1 — Petits correctifs

Terminée (avant la liste autonome) : rafraîchissement `clipper_test.py`
toutes les 2s, affichage de l'état réel de la tâche (file/pris par un
worker/tentative n sur m/repris après interruption), normalisation des
hashtags (minuscules, dédoublonnés, avec `#`), exposition admin de
`step_history` et des lignes Gemini "démarrée/peut-être facturée".

## Tâche 2 — File d'attente, phase B (créneaux, retries, disjoncteur Pi)

**Terminée, avec un périmètre volontairement réduit documenté ci-dessous.**

Fait et câblé :
- `compute_backoff_seconds` (exponentiel + jitter) — `fail_task` l'utilise
  par défaut ; une perte de worker (reaper) n'ajoute jamais de backoff.
- Créneaux de ressources génériques (`ensure_resource_slots`,
  `acquire_resource_slot`, `release_resource_slot`,
  `release_orphaned_resource_slots`, `resource_slot` context manager) —
  table `orphee_task_resource_slots`. Le reaper du worker libère les
  créneaux orphelins à chaque tick.
- `requeue_without_consuming_attempt` + exception
  `TaskRequeueWithoutAttempt` — le worker la traduit en remise en file SANS
  décompte de tentative (distinct d'un échec métier).
- Disjoncteur Pi/proxy résidentiel (`orphee_circuit_breaker_state`,
  closed→open→half_open avec UNE sonde unique, un seul mail admin
  dédupliqué par ouverture) — câblé dans `clipper_pipeline.py` : vérifié
  AVANT tout téléchargement proxyé (YouTube/Instagram/TikTok), succès/échec
  enregistrés après chaque tentative réelle de téléchargement proxyé,
  classification stricte des échecs (403/429/connexion refusée/timeout
  SOCKS seulement — jamais une vidéo corrompue ou un format non supporté).

**Décision assumée (périmètre réduit)** : les créneaux `gemini`,
`ffmpeg_cpu` et `transcription` sont créés et configurables
(`RESOURCE_SLOTS_*`) mais **seul `transcription` est réellement consommé**
— par la nouvelle tâche de transcription par extrait (tâche 5). `gemini`
et `ffmpeg_cpu` ne sont pas câblés dans le pipeline d'analyse principal :
`clipper_analysis` est une tâche MULTI-RESSOURCES (téléchargement puis
Gemini puis ffmpeg, parfois en parallèle) alors que le modèle "un créneau
pour toute la durée de la tâche" convient surtout aux tâches
MONO-RESSOURCE à venir (téléchargement seul, rendu seul — tâches 6/7).
Câbler un créneau Gemini/ffmpeg AU NIVEAU DE CHAQUE APPEL interne (plusieurs
par analyse, en concurrence bornée par `CLIPPER_CHUNK_CONCURRENCY`) aurait
demandé de faire traverser le bail (`lease`) à travers de nombreuses
fonctions non préparées pour ça (`_download_one_variant`,
`_make_lowres_and_audio`, etc.) — refactor disproportionné sous contrainte
de temps, risque de régression élevé sur un pipeline déjà très testé.
L'infrastructure est prête, documentée, testée ; son câblage pour
`gemini`/`ffmpeg_cpu` reste à faire quand une tâche mono-ressource (tâche
7, rendu) en aura un besoin plus naturel.

Fichiers créés/modifiés : `app/task_queue.py` (gros ajout),
`app/worker.py`, `app/config.py`, `app/services/clipper_pipeline.py`,
`app/services/email.py` (+`send_pi_circuit_breaker_alert`),
`.env.example`. Migrations `70_orphee_task_resource_slots.sql`,
`71_orphee_circuit_breaker_state.sql`. Tests : gros ajout dans
`test_task_queue.py`, `test_worker_grace_period.py`,
`test_clipper_pipeline.py`.

## Tâche 3 — Argent et erreurs

**Terminée.**

- Code dédié `PROVIDER_BILLING_EXHAUSTED` (402 Gemini OU Whisper/OpenAI) —
  classé `permanent`, jamais de crédit consommé (déjà garanti par
  l'architecture existante : seule une analyse réussie avec contenu
  consomme du crédit). Disjoncteur de facturation dédié (colonnes
  `orphee_metrics.billing_kill_switch_*`) : armé automatiquement sur 402,
  bloque toute NOUVELLE analyse/retry-coûteux tant qu'un admin ne l'a pas
  explicitement réarmé (`POST /admin/clipper/billing-status/rearm`) — jamais
  réarmé automatiquement par un succès ultérieur. Un seul mail admin tant
  que le disjoncteur reste ouvert (réutilise le mécanisme `gemini_alert_sent`
  existant). Logique centralisée dans `services/budget.py`
  (`handle_billing_exhausted`), partagée par l'analyse principale ET la
  transcription par extrait (tâche 5).
- Plafonds budgétaires globaux jour/mois (`BUDGET_DAILY_CAP_USD`,
  `BUDGET_MONTHLY_CAP_USD`, 0 = désactivé) calculés sur la dépense RÉELLE
  enregistrée (nouveau journal global `orphee_global_cost_log`, alimenté à
  chaque coût Gemini+Whisper ET verify ET whisper-par-extrait). Code
  `BUDGET_CAP_REACHED`, alerte admin dédupliquée (réutilise le mécanisme de
  dédup du disjoncteur Pi). Vérifié au LANCEMENT seulement (`POST
  /clipper/sources`, et `/retry` uniquement si un nouveau coût serait
  engagé) — les tâches déjà lancées finissent toujours.
- Revue du catalogue d'erreurs : les 3 étapes non critiques
  (proxy_720p/thumbnails/verify) utilisaient `INTERNAL` en dur même pour une
  erreur ffmpeg/yt-dlp connue — corrigées pour passer par le même
  catalogue de motifs que les étapes critiques. `SOURCE_FILE_CORRUPT`
  manquait dans la table de statuts HTTP du routeur (retombait sur 500) —
  ajouté (422), ainsi que les 2 nouveaux codes (503).
  **Documentation complète** : `orphee/docs/error_catalogue.md` (table
  code/HTTP/error_kind/message FR/action/déclencheur).

Fichiers créés/modifiés : `app/services/clipper_errors.py`,
`app/services/budget.py` (nouveau), `app/clipper_store.py` (+6 fonctions),
`app/services/clipper_pipeline.py`, `app/services/email.py`
(+`send_budget_cap_alert`), `app/routers/clipper.py`,
`app/routers/admin_clipper.py` (+2 endpoints), `app/config.py`,
`.env.example`, `orphee/docs/error_catalogue.md` (nouveau). Migrations
`72_orphee_billing_kill_switch.sql`, `73_orphee_global_cost_log.sql`.
Tests : `test_clipper_errors.py`, `test_clipper_billing_and_budget.py`
(nouveau), `test_budget.py` (nouveau), ajouts dans `test_clipper_pipeline.py`.

## Tâche 4 — Réglages admin versionnés (API seule, pas de front)

**Terminée pour l'infrastructure + câblage d'un sous-ensemble représentatif,
périmètre réduit documenté ci-dessous.**

Infrastructure générique (`app/admin_settings.py`) : une seule table
`orphee_admin_settings` (jamais écrasée/supprimée — chaque changement = une
nouvelle version) + `orphee_admin_settings_audit` (qui/quoi/quand/avant/
après, écrit dans la MÊME transaction que chaque changement). La sémantique
`effective_from` donne gratuitement : (a) "une seule version active" pour
les réglages simples (kill switches, modèles, paramètres clipper), ET (b)
"prix en vigueur au moment de l'appel" pour les tarifs (en passant
`as_of=<date de l'appel>`) — un seul mécanisme pour les deux besoins du
brief. Rollback = ajoute une NOUVELLE version recopiant une ancienne valeur
(jamais une réactivation en place). Cache court par process
(`SETTINGS_CACHE_TTL_SECONDS`, défaut 10s), invalidé immédiatement à
l'écriture DANS LE PROCESS qui écrit ; un autre process (ex. le worker si
l'écriture vient de l'api) converge dans la fenêtre TTL — pas de
notification inter-process (non demandée, aurait été hors scope).

Endpoints (tous admin-only, préfixe `/admin`) :
`GET /admin/settings`, `GET /admin/settings/{key}`,
`GET /admin/settings/{key}/history`, `PUT /admin/settings/{key}`,
`POST /admin/settings/{key}/rollback`, `GET /admin/settings/audit`.

Clés réglables et câblage réel dans le pipeline :
| Clé | Câblée dans le code ? |
|---|---|
| `gemini_model`, `gemini_verify_model` | OUI — `gemini_clipper.py`/`gemini_verify.py` résolvent l'admin setting avant chaque appel, repli sur `GEMINI_MODEL`/`GEMINI_VERIFY_MODEL`. |
| `clipper_chunk_seconds`, `clipper_chunk_overlap_seconds`, `clipper_chunk_concurrency`, `clipper_thinking_level` | OUI — résolus dans `clipper_pipeline._detect_and_transcribe` avant l'appel Gemini (mode chunked et single). |
| `budget_daily_cap_usd`, `budget_monthly_cap_usd` | OUI — `services/budget.py` consulte l'admin setting avant son repli env (tâche 3). |
| `kill_switch_analyses` | OUI — nouveau garde-fou manuel dans `budget.assert_launch_allowed`, distinct du disjoncteur de facturation automatique. |
| `clipper_default_monthly_quota` | OUI — `POST /admin/users` (création de compte) : si `clipper_monthly_quota` n'est pas précisé par l'appelant, repli sur ce réglage (avant : toujours 0 en dur). |
| `gemini_input_price_per_m`, `gemini_output_price_per_m`, `whisper_price_per_minute`, `gemini_verify_input_price_per_m`, `gemini_verify_output_price_per_m` | **NON** — réglables/versionnées en base (prêtes), mais `services/pricing.py` reste 100% synchrone et lit encore directement les variables d'env. Les convertir en async pour consulter `admin_settings` aurait touché plusieurs points d'appel (dont `routers/clipper.py`) et leurs tests existants sous contrainte de temps — périmètre volontairement reporté. |
| `kill_switch_downloads`, `kill_switch_renders` | **NON (rien à bloquer encore)** — aucun point de consommation n'existe tant que les tâches 6/7 (téléchargement et rendu sur la file) ne sont pas construites. Les clés/endpoints existent déjà, prêtes à l'emploi dès que ces tâches démarreront. |
| `clipper_prompt_detection` | **NON** — le prompt de détection Gemini reste géré au niveau CODE (`PROMPT_VERSION`, `services/prompts/clipper_moments.py`, déjà versionné et déjà enregistré par analyse). Le transformer en texte édité dynamiquement par un admin demanderait de restructurer `build_prompt_v4` (fonction Python complexe) en template de texte — risque élevé sur un prompt déjà finement calé, non fait. La clé existe dans le registre, prête pour ce refactor futur. |

Fichiers créés/modifiés : `app/admin_settings.py` (nouveau),
`app/routers/admin_settings.py` (nouveau), `app/main.py`,
`app/config.py`, `.env.example`, `app/services/gemini_clipper.py`,
`app/services/gemini_verify.py`, `app/services/clipper_pipeline.py`,
`app/services/budget.py`, `app/routers/admin.py`. Migration
`74_orphee_admin_settings.sql`. Tests : `test_admin_settings.py` (nouveau,
versionnement/rollback/audit/cache/`effective_from` historique), ajouts
dans `test_budget.py`.

## Tâche 5 — Phase C : transcription Whisper par extrait sélectionné

**Terminée, avec deux décisions de périmètre honnêtes documentées
ci-dessous.**

- Nouveau type de tâche `clipper_transcribe_extract` (même file `clipper`,
  même worker), handler `handle_clipper_transcribe_extract`. Nouvel
  endpoint utilisateur `POST /clipper/moments/{moment_id}/transcribe`
  (corps `{subtitle_language?}`) → enfile la tâche, retourne `202`.
- Audio extrait LOCALEMENT depuis un fichier déjà sur disque — jamais de
  retéléchargement : priorité `audio.mp3` (le plus léger) > `lowres.mp4` >
  `raw.mp4`, nouvelle fonction `ffmpeg.extract_audio_segment_mono` (coupe +
  mono 32kbps en une seule passe). Conversion coordonnées source
  absolues → fichier-relatif via `requested_start_seconds` de la source.
- Timestamps recalés sur la timeline SOURCE (réutilise
  `clipper_timeline.offset_words`, déjà utilisé par le recalage principal).
- Cache exact (moment, plage, langue cible, modèle) — nouvelle table
  `orphee_clipper_extract_transcripts`, index unique avec
  `COALESCE(subtitle_language, '')` (sinon deux lignes "langue d'origine"
  ne seraient jamais vues en conflit par Postgres, NULL ≠ NULL). Une
  reprise qui retombe sur EXACTEMENT la même config ne rappelle jamais
  Whisper. Une ligne `pending` est posée avant l'appel (même esprit que les
  tranches Gemini, brief phase A) — visible admin si interrompue en plein
  appel.
- Créneau de ressource `transcription` (tâche 2) réellement consommé ici —
  ferme la boucle laissée ouverte à la tâche 2.
- Coût journalisé dans le journal global (tâche 3, compte pour les
  plafonds budgétaires) et exposé **admin seulement** :
  `GET /admin/clipper/sources/{source_id}/extract-transcripts`.
- Solde épuisé (402) sur cette tâche déclenche le MÊME disjoncteur de
  facturation que l'analyse principale (`budget.handle_billing_exhausted`
  partagé).

**Décision 1 (bornes du moment)** : le schéma réel de
`orphee_clipper_moments` stocke `segments` (JSONB, une liste — un moment
peut avoir plusieurs segments, ex. format "compilation") et non des
colonnes plates `start_seconds`/`end_seconds` comme je l'avais supposé au
départ (corrigé après un échec de test qui l'a révélé). La plage
transcrite est `[min(start de tous les segments), max(end de tous les
segments)]` — couvre bien le cas courant (1 segment) exactement, et une
approximation raisonnable (inclut l'éventuel écart entre segments) pour le
cas multi-segments, plutôt qu'une transcription segment-par-segment
(hors scope sous contrainte de temps).

**Décision 2 (traduction des sous-titres)** : le brief demande que "la
traduction réutilise le mécanisme existant" — **ce mécanisme n'existe pas**
(`orphee_clipper_translations` est un schéma réservé, vide, dont le
commentaire de sa propre migration dit littéralement "pas de service de
traduction pour l'instant"). Whisper ne traduit QUE vers l'anglais (pas
vers une langue cible arbitraire). Plutôt que de fabriquer une fausse
traduction, `transcribe_extract` **refuse explicitement**
(`subtitle_language` différent de la langue audio d'origine → erreur claire)
— une langue identique à l'originale n'est pas traitée comme une demande de
traduction (transcrit normalement). La clé de cache intègre déjà
`subtitle_language` pour que l'intégration d'un vrai service de traduction,
le jour où il existera, n'ait besoin d'aucun changement de schéma.

Fichiers créés/modifiés : `app/services/clipper_extract_transcribe.py`
(nouveau), `app/clipper_store.py` (+6 fonctions), `app/clipper_task_handler.py`
(+handler), `app/routers/clipper.py` (+endpoint), `app/routers/admin_clipper.py`
(+endpoint), `app/services/ffmpeg.py` (+`extract_audio_segment_mono`),
`app/services/budget.py` (+`handle_billing_exhausted` partagé, déplacé
depuis `clipper_pipeline.py`). Migration
`75_orphee_clipper_extract_transcripts.sql`. Tests :
`test_clipper_extract_transcribe.py` (nouveau, tout mocké),
`test_clipper_extract_transcripts_store.py` (nouveau, DB réelle), ajouts
dans `test_clipper_task_handler.py`.

---

## Ce qui n'a pas été fait

### Tâche 6 — Téléchargement simple sur la file

**Non commencée.** Raison : le téléchargement simple actuel
(`POST /jobs/download`, `routers/video.py`) vit dans un sous-système
entièrement différent de celui construit aujourd'hui (`job_store.py` en
mémoire + `orphee_jobs`, exécuté via `BackgroundTasks.add_task` dans le
process API — pas de file, pas de bail, pas de reprise). Le migrer vers
`task_queue.py` est un chantier réel mais BORNÉ (le remplacement de
`background_tasks.add_task(...)` par `task_queue.enqueue_task(...)`
préserverait la forme de réponse HTTP actuelle à l'identique ; le
disjoncteur Pi et les créneaux de ressources de la tâche 2 sont déjà
génériques et réutilisables tels quels). Je n'ai pas eu le temps de
l'aborder dans cette session sans risquer de le faire à la hâte sur une
fonctionnalité de production active que je n'ai pas touchée aujourd'hui.
**Pour la prochaine session** : nouveau `task_type` (ex. `video_download`),
un handler dans un nouveau fichier qui appelle l'actuelle
`_run_download_pipeline` en lui passant un `lease`, remplacer
`background_tasks.add_task` par `task_queue.enqueue_task` dans
`create_download_job`, réutiliser `task_queue.circuit_breaker_may_proceed(task_queue.RESOURCE_PI_DOWNLOAD, lease)`
et un nouveau créneau de ressource dédié. Documenter tout changement visible
côté front (il ne devrait y en avoir aucun si la forme de réponse reste
identique).

### Tâche 7 — Montage/rendu (phase 4)

**Non commencée — reconnaissance du code existant faite (demandée
explicitement par le brief avant tout travail sur cette tâche).**

Résumé des trouvailles (rapport complet d'un sous-agent dédié, conservé
dans l'historique de session) :
- Les 4 "thèmes" actuels (`top`/`classic`/`minimal`/`expanded`,
  `services/ffmpeg.py`) sont du code Python en dur (constantes module +
  4 closures imbriquées dans `build_filter_complex`), PAS un schéma de
  données — rien à migrer tel quel, juste des recettes ffmpeg réutilisables
  (flou d'arrière-plan, crop-to-fill, overlay de texte en PNG via Pillow).
- **Aucun concept de "layers"/split multi-zones n'existe** — chaque thème a
  EXACTEMENT une zone vidéo (pas de split cam+gameplay, pas de slots
  positionnés/redimensionnables). Le nouveau système (jusqu'à 2 "layer
  slots") est entièrement à construire, aucun précédent à copier.
- **Aucun générateur ASS/karaoke** — tout le texte passe par des PNG
  Pillow + overlay ffmpeg, jamais de sous-titres timés mot-par-mot ni de
  karaoké.
- **Aucune notion de version de template** nulle part.
- **La table `orphee_clipper_clip_settings` mentionnée dans le brief
  n'existe PAS en base** (contrairement à ce que je croyais avant la
  reconnaissance) — seulement anticipée dans des commentaires de code/
  migration ("clip_settings et rendus restent attachés à leur moment
  d'origine, même superseded"). `orphee_jobs` (table du rendu actuel) n'a
  même pas de colonne `moment_id` aujourd'hui. **Le pont clipper ↔ rendu
  est entièrement à créer.**
- Convention de nommage réutilisable pour le nouveau schéma : les objets de
  style actuels (`titleStyle`/`subtitleStyle`/`idStyle`) utilisent déjà
  `size/color (0xRRGGBB)/font/border/opacity/position/animation` — à
  garder pour rester cohérent.

Raison de ne pas avoir implémenté le reste : c'est, de loin, le plus gros
chantier de la liste (schéma de template versionné, moteur de génération
de commande ffmpeg pur/testable séparé de l'exécution, rendu par lot avec
validation amont complète, 1080p à la demande via le proxy existant,
fusion de segments proches, email de fin de lot, re-montage versionné...).
L'entreprendre sérieusement (avec tests et sans improvisation) aurait
demandé au moins autant de temps que tout le reste de cette session
combiné. Je préfère livrer un rapport honnête et une reconnaissance utile
plutôt qu'une implémentation bâclée d'un système aussi structurant.

### Tâche 8 — Types de crédit et priorité

**Non commencée** (explicitement marquée "si le temps le permet" dans le
brief, et dépend conceptuellement de la tâche 7 pour que "render réservé à
coût 0" ait un sens concret). La colonne `credit_type` et le champ
`priority` mentionnés dans le brief n'existent pas encore dans
`orphee_tasks` — à ajouter en même temps que la tâche 6 ou 7 (migration
additive simple : `ALTER TABLE orphee_tasks ADD COLUMN credit_type ...`,
`ADD COLUMN priority ...` — `task_queue.claim_next_task` trie déjà sur
`priority DESC`, la colonne existe déjà en fait, vérifié : triviale à
exposer/documenter, pas à construire).

---

## Migrations ajoutées (toutes additives, appliquées sur athena réel)

70 à 75 — `orphee_task_resource_slots`, `orphee_circuit_breaker_state`,
colonnes `billing_kill_switch_*` sur `orphee_metrics`,
`orphee_global_cost_log`, `orphee_admin_settings` +
`orphee_admin_settings_audit`, `orphee_clipper_extract_transcripts`.
Aucun DROP/TRUNCATE/DELETE, aucun renommage destructeur.

## Nouvelles variables d'environnement (toutes dans `.env.example` avec une valeur sûre)

`APP_LOG_DIR/MAX_BYTES/BACKUP_COUNT`, `GEMINI_CALL_TIMEOUT_SECONDS`,
`WHISPER_CALL_TIMEOUT_SECONDS`, `SSE_SAFETY_TIMEOUT_SECONDS`,
`SSE_DISCONNECTED_POLL_SECONDS`, `RESOURCE_SLOTS_{PI_DOWNLOAD,GEMINI,FFMPEG_CPU,TRANSCRIPTION}`,
`RESOURCE_CONTENTION_RETRY_SECONDS`, `RETRY_BACKOFF_{BASE,MAX}_SECONDS`,
`RETRY_BACKOFF_JITTER_RATIO`, `PI_CIRCUIT_BREAKER_{FAILURE_THRESHOLD,OPEN_SECONDS,ALERT_DEDUP_SECONDS}`,
`BUDGET_{DAILY,MONTHLY}_CAP_USD`, `BUDGET_CAP_ALERT_DEDUP_SECONDS`,
`SETTINGS_CACHE_TTL_SECONDS`.

## Nouveaux endpoints (⚠ = admin seulement)

- `POST /clipper/moments/{moment_id}/transcribe` — utilisateur, lance la
  transcription d'un extrait (tâche 5).
- ⚠ `GET /admin/clipper/billing-status` — état disjoncteur facturation +
  dépense réelle vs plafonds + état disjoncteur Pi.
- ⚠ `POST /admin/clipper/billing-status/rearm` — réarme le disjoncteur de
  facturation.
- ⚠ `GET /admin/clipper/sources/{source_id}/extract-transcripts` —
  transcriptions par extrait, coûts inclus.
- ⚠ `GET /admin/settings`, `GET /admin/settings/{key}`,
  `GET /admin/settings/{key}/history`, `PUT /admin/settings/{key}`,
  `POST /admin/settings/{key}/rollback`, `GET /admin/settings/audit` —
  réglages admin versionnés (tâche 4).

## Changements d'API que le front doit connaître

- **Aucun endpoint existant n'a changé de forme de réponse.**
- `POST /admin/users` : `clipper_monthly_quota` est maintenant optionnel
  (`null`/omis = repli sur le réglage admin `clipper_default_monthly_quota`,
  défaut 0 — comportement inchangé tant qu'aucun admin n'a réglé cette
  clé). Si le front envoyait toujours explicitement `0`, aucun changement
  de comportement.
- Nouveaux codes d'erreur possibles sur `/clipper/sources` (POST) et
  `/clipper/sources/{id}/retry` (POST, si un nouveau coût serait engagé) :
  `PROVIDER_BILLING_EXHAUSTED` et `BUDGET_CAP_REACHED` (HTTP 503) — à
  afficher comme "service IA temporairement indisponible", avec l'`action`
  fournie dans la réponse. N'apparaissent qu'en cas de solde épuisé ou de
  plafond atteint ; invisibles sinon.
- `SOURCE_FILE_CORRUPT` a maintenant le bon code HTTP (422, au lieu de 500
  par défaut) — aucun changement de forme, juste le bon statut HTTP enfin
  appliqué.

## Blocages rencontrés (et comment ils ont été résolus)

- **Faux départ sur le schéma `orphee_clipper_moments`** (tâche 5) :
  j'ai supposé des colonnes plates `start_seconds`/`end_seconds` alors que
  le vrai schéma stocke `segments` (JSONB, liste) — révélé par un test qui
  a échoué contre la vraie base. Corrigé en recalculant la plage comme
  `[min(start), max(end)]` sur tous les segments du moment.
- **`YTDLP_PROXY_PLATFORMS` vide dans cet environnement de dev** (tâche 2)
  a fait échouer deux tests qui supposaient implicitement les valeurs par
  défaut de prod — corrigé en forçant explicitement cette config dans les
  tests concernés plutôt que de dépendre de l'environnement réel.
  **Important pour la suite** : cet environnement de dev a le proxy
  résidentiel désactivé par choix (`.env`, valeur vide volontaire) — toute
  future reconnaissance ne doit pas supposer que la config de prod est en
  place ici.
- **Comparaison UUID vs string** dans `circuit_breaker_may_proceed`
  (demi-ouvert) — `half_open_probe_task_id` revient de Postgres comme un
  objet `UUID`, comparé par erreur à `lease.task_id` (une `str`) ; toujours
  `False`. Corrigé avec `str(...)` des deux côtés. Révélé par un test dédié
  à la désignation de la sonde unique.
- **Flake ponctuel non reproduit** : une seule fois, deux tests de créneaux
  de ressources ont échoué ensemble en pleine suite (jamais seuls, jamais
  reproduit sur 4 relances consécutives de la suite complète après
  investigation) — probablement une contention Docker passagère liée à mes
  propres commandes en parallèle à ce moment précis, pas un bug de
  logique confirmé. À surveiller si ça devait réapparaître en CI.

## Commandes de test manuel pour ton retour

```bash
# 1. Suite complète (dans le conteneur, après avoir resynchronisé si besoin) :
docker cp orphee/app/. olympe-orphee:/app/app/
docker cp orphee/tests/. olympe-orphee:/app/tests/
docker exec olympe-orphee python -m pytest /app/tests -q

# 2. Disjoncteur de facturation — état et réarmement (admin) :
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://.../admin/clipper/billing-status
curl -s -X POST -H "Authorization: Bearer $ADMIN_TOKEN" https://.../admin/clipper/billing-status/rearm

# 3. Réglages admin — lister, régler, historique, rollback :
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://.../admin/settings
curl -s -X PUT -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"value": "gemini-3-pro-preview"}' https://.../admin/settings/gemini_model
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://.../admin/settings/gemini_model/history
curl -s -X POST -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"version": 1}' https://.../admin/settings/gemini_model/rollback

# 4. Transcription d'un extrait sélectionné (utilisateur, sur une source déjà analyzed) :
curl -s -X POST -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{}' https://.../clipper/moments/<moment_id>/transcribe
# puis, admin, vérifier le coût :
curl -s -H "Authorization: Bearer $ADMIN_TOKEN" https://.../admin/clipper/sources/<source_id>/extract-transcripts

# 5. Vérifier qu'un budget cap bloque bien une nouvelle analyse sans bloquer celles en cours :
curl -s -X PUT -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"value": 0.01}' https://.../admin/settings/budget_daily_cap_usd
# -> une nouvelle analyse doit renvoyer 503 BUDGET_CAP_REACHED ; remettre à 0 pour désactiver :
curl -s -X PUT -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"value": 0}' https://.../admin/settings/budget_daily_cap_usd
```

Pas de test manuel avec un VRAI appel Gemini/Whisper/yt-dlp payant n'a été
fait (règle absolue) — tout ce qui précède est vérifiable sans frais, ou
avec les coûts déjà engagés par un run réel que tu lanceras toi-même.

---

## Addendum — suite à ta relecture (même jour)

Quatre demandes traitées dans l'ordre, puis la tâche 6.

### 1. Réglages non câblés : prix câblés, le reste refusé explicitement

- **Prix câblés** : `services/pricing.py` consulte maintenant
  `admin_settings.get_effective(...)` pour les 5 prix (`gemini_input_price_per_m`,
  `gemini_output_price_per_m`, `whisper_price_per_minute`,
  `gemini_verify_input_price_per_m`, `gemini_verify_output_price_per_m`) —
  lu "au moment de l'appel" (repli sur la coupure promo/standard par date,
  `GEMINI_PROMO_END_DATE`, si aucun admin n'a rien réglé). `pricing.py` est
  donc devenu `async` partout (et ses 2 appelants : `clipper_pipeline.py`,
  `routers/clipper.py` — `_source_view`/`_history_detail_view` sont
  devenues `async` par ricochet). Tests : `test_pricing.py` adapté,
  `test_pricing_admin_wiring.py` (nouveau, DB réelle, bout en bout).
- **Réglages non câblés** (`clipper_prompt_detection`,
  `kill_switch_downloads`, `kill_switch_renders`) : `PUT`/`rollback` renvoient
  maintenant `409` avec un message explicite ("n'est pas encore câblé...
  aucun effet"), et `GET /admin/settings`/`GET /admin/settings/{key}`
  exposent un champ `"active"` (`false` pour ces 3 clés, `true` pour toutes
  les autres, y compris les prix). Fichiers : `routers/admin_settings.py`
  (registre étendu à `(validateur, repli, actif)`), `services/pricing.py`,
  `services/clipper_pipeline.py`, `routers/clipper.py`. Tests :
  `test_admin_settings_router.py` (nouveau).

### 2. Limite globale de concurrence sur les analyses

Nouveau créneau `task_queue.RESOURCE_ANALYSIS` ("analysis"), configurable
(`RESOURCE_SLOTS_ANALYSIS`, défaut 3) — tenu pour TOUTE la durée d'une
tâche `clipper_analysis` (pas par appel interne, contrairement aux
créneaux de la tâche 2) : acquis en tout premier dans
`clipper_task_handler.handle_clipper_analysis`, relâché dans un `finally`
(succès, échec métier, ou annulation). Aucun créneau libre -> lève
`TaskRequeueWithoutAttempt` AVANT tout travail (pas de crédit touché, pas
de tentative consommée). Fichiers : `config.py`, `task_queue.py`,
`worker.py` (création du créneau au démarrage), `clipper_task_handler.py`.
Tests : `test_clipper_task_handler.py` (3 nouveaux cas).

### 3. Audit d'isolation des tests touchant la vraie base Athena

8 fichiers touchent réellement PostgreSQL (`grep` sur
`psycopg.AsyncConnection.connect(DATABASE_URL` dans `orphee/tests/`) :
`test_admin_settings.py`, `test_clipper_billing_and_budget.py`,
`test_clipper_extract_transcripts_store.py`, `test_clipper_step_history.py`,
`test_gemini_chunk_persistence_concurrency.py`,
`test_pricing_admin_wiring.py`, `test_worker_grace_period.py`,
`test_task_queue.py`. 7 sur 8 étaient déjà proprement isolés (utilisateur/
clé unique par test + suppression en fin de test via `yield` + cascade FK,
ou remise à zéro pour les tables à une seule ligne).

**1 bug trouvé et corrigé** : `test_admin_settings.py` écrivait de vraies
lignes dans `orphee_admin_settings`/`orphee_admin_settings_audit` (clé
`test-setting-*` unique par test) mais ne les supprimait jamais — 132
lignes accumulées sur mes propres runs précédents dans cette session.
Corrigé (la fixture `setting_key` nettoie maintenant en fin de test,
vérifié par une relance qui ne fait plus grossir la table) et les 132
lignes déjà accumulées supprimées manuellement (`DELETE ... WHERE
setting_key LIKE 'test-setting-%'` — portée strictement limitée au
préfixe de test, aucune donnée réelle touchée). Confirmé par un comptage
après coup : 0 ligne résiduelle dans toutes les tables concernées après 2
relances complètes de la suite.

Note sans rapport avec les tests automatisés : 3 comptes `orphee_users`
nommés `test`/`test2`/`test3`, datés du 2026-04-27 (bien avant cette
session) — pas créés par la suite de tests, laissés tels quels (règle
absolue : jamais supprimer des données utilisateur sans qu'on me le
demande explicitement).

### 4. Tâche 6 — téléchargement simple sur la file

Fait, selon le plan du rapport initial, avec deux limitations découvertes
en le construisant et documentées ci-dessous (pas des échecs silencieux).

- Nouveau type de tâche `video_download` (nouvelle file `"video"` —
  `WORKER_QUEUES` passe à `clipper,video` par défaut, un seul service
  worker continue de consommer les deux comme prévu dès la phase A).
  Handler dédié `app/video_download_task_handler.py` : vérifie le
  disjoncteur Pi partagé avec le clipper (`task_queue.circuit_breaker_may_proceed`,
  même ressource physique — logique de classification extraite dans un
  nouveau module partagé `services/pi_circuit_breaker.py`, réutilisable
  sans dupliquer celle de `clipper_pipeline.py` qui reste inchangée par
  prudence), acquiert un nouveau créneau dédié `RESOURCE_DOWNLOAD`
  (`RESOURCE_SLOTS_DOWNLOAD`, défaut 3, même esprit que `RESOURCE_ANALYSIS`),
  appelle le pipeline de téléchargement EXISTANT inchangé
  (`routers/video.py._run_download_pipeline`), puis relit le statut réel du
  job pour distinguer succès/échec (même principe que
  `handle_clipper_analysis`).
- `POST /jobs/download` enfile désormais via `task_queue.enqueue_task` au
  lieu de `BackgroundTasks.add_task` — **la forme de la réponse HTTP est
  identique**, seul le PROCESS qui exécute change (un worker séparé plutôt
  que l'API elle-même).
- **Bug latent trouvé et corrigé en cours de route** : `get_active_job_for_user`
  (vérifie "un job actif existe déjà") lit un dict EN MÉMOIRE propre à
  CHAQUE process. Un job exécuté par le worker ne serait jamais vu comme
  terminé par l'API (qui l'a créé en mémoire mais ne reçoit plus aucune
  mise à jour) — bloquant tout nouveau job (rendu OU téléchargement) pour
  cet utilisateur POUR TOUJOURS après son premier téléchargement sur la
  file. Corrigé par une nouvelle fonction DB
  (`job_store.db_get_active_job_for_user`), utilisée maintenant par
  `/render` ET `/download` (les deux en bénéficient, pas seulement le
  nouveau chemin). Testé (`test_job_store_active_job.py`, DB réelle,
  reproduit explicitement ce scénario).

**Changements de comportement documentés (inévitables, brief point 4)** :
- **SSE sans progression "en direct" pour un téléchargement mis en file** :
  `_sse_generator` (utilisé par `GET /jobs/{id}/stream`) a un repli DB
  (`db_get_job`) quand le job n'est pas dans la mémoire de CE process —
  nécessaire pour qu'il se termine un jour, mais les messages
  intermédiaires ("Téléchargement en cours...") posés par `yt_dlp.download()`
  via `update_job()` sont écrits dans la mémoire du WORKER, jamais vus par
  l'API : le flux SSE reste sur le statut DB (figé à `pending` tout du
  long) puis saute directement à `done`/`failed` à la fin. Le statut FINAL
  reste toujours correct ; seule la progression intermédiaire disparaît
  pour ce chemin précis (le rendu, resté sur `BackgroundTasks`, n'est pas
  concerné).
- **`DELETE /jobs/{id}` n'annule plus réellement un téléchargement déjà
  pris par un worker** : `job_store.cancel_job` tue un sous-processus
  enregistré dans `_processes`, un dict EN MÉMOIRE lui aussi propre au
  process qui a lancé `yt-dlp` — donc le process WORKER, jamais celui de
  l'API qui reçoit le DELETE. Annuler marque bien le job `cancelled` côté
  API, mais le téléchargement continue réellement jusqu'à sa fin (succès
  ou échec) côté worker. **Cette limitation existe déjà, à l'identique,
  pour une analyse clipper** (`orphee_tasks.cancel_requested` est posé par
  `task_queue.cancel_task` mais n'est consulté NULLE PART par
  `worker.py._execute_task` ni par aucun pipeline — vérifié par recherche
  dans tout le code, confirmé absent) : ce n'est pas une régression propre
  à cette tâche, mais un manque pré-existant de toute la file, maintenant
  aussi visible sur les téléchargements. Le corriger demanderait de câbler
  `cancel_requested` dans la boucle du worker ET dans chaque pipeline (une
  fonctionnalité à part, plus large, non construite aujourd'hui même pour
  le clipper — proposé comme prochaine étape distincte, pas improvisé ici
  sous contrainte de temps).

Fichiers créés/modifiés : `app/video_download_task_handler.py` (nouveau),
`app/services/pi_circuit_breaker.py` (nouveau), `app/job_store.py`
(+`db_get_active_job_for_user`), `app/routers/video.py` (enqueue au lieu de
BackgroundTasks pour /download, repli DB dans `_sse_generator`, les deux
endpoints utilisent `db_get_active_job_for_user`), `app/worker.py` (fusion
des handlers clipper+video, créneau `RESOURCE_DOWNLOAD` au démarrage),
`app/config.py`, `.env.example`, `docker-compose.yml` (`WORKER_QUEUES`).
Tests : `test_video_download_task_handler.py` (nouveau, tout mocké),
`test_job_store_active_job.py` (nouveau, DB réelle).

Suite complète verte après chaque étape ci-dessus (439 tests, 2 relances
consécutives sans échec). Rebuild final `orphee`+`orphee-worker` refait et
revérifié après cet addendum (voir horodatage du démarrage dans les logs
Docker au moment de la lecture de ce rapport).

---

## Addendum 2 — correction des deux régressions de la tâche 6 (même jour)

Les deux changements de comportement documentés dans l'addendum 1 étaient
de vraies régressions utilisateur, pas des limitations acceptables — corrigés
pour TOUTE la file (infrastructure générique dans `task_queue.py`/
`worker.py`, pas un correctif ad hoc limité au téléchargement), avec tests.

### Progression en direct

- `task_queue.ProgressReporter` (nouveau, générique) : écriture dans
  `orphee_tasks.progress` à débit limité (`report_soon`, 1,5s par défaut,
  non bloquant — le dernier appel "gagne", jamais de file d'attente).
  Réutilisable par n'importe quel futur type de tâche, pas seulement le
  téléchargement.
- `job_store.py` : un `ContextVar` (`set_progress_reporter`/lu par
  `update_job`) reflète `status`/`message` vers ce reporter **sans changer
  la signature d'aucun appelant existant** (`yt_dlp.download`,
  `ffmpeg.render_video`...) — posé une fois par le handler de tâche avant
  d'appeler le pipeline. Fonctionne même quand le job n'est pas dans la
  mémoire de ce process (le cas réel à corriger : `update_job` continue de
  renvoyer `None` pour l'appelant, mais reflète quand même les kwargs reçus).
  `None` hors contexte de file (rendu, resté sur `BackgroundTasks`) :
  comportement inchangé dans ce cas précis.
- `routers/video.py:_sse_generator` : repli DB enrichi du `progress` de la
  tâche associée (`task_queue.get_latest_task_for_entity("video_job", ...)`),
  et réveil sur LISTEN/NOTIFY (`task_events.bus`, déjà utilisé par le
  clipper — réutilisé tel quel, pas un second mécanisme) au lieu d'un
  polling à 0.5s pour CE chemin précis seulement — le rendu (toujours en
  mémoire, jamais dans `orphee_tasks`) garde son polling 0.5s original,
  intact. Même forme d'événements SSE qu'avant, aucun changement front.

### Annulation réelle

- `orphee_tasks` avait déjà tout ce qu'il fallait (`cancel_requested`,
  `progress`, le statut `'cancelled'`, et même un trigger NOTIFY sur
  changement de statut/progress) — posé en phase A, jamais câblé jusqu'ici.
- `task_queue._heartbeat_sync_with_cancel_check` (nouveau, le heartbeat
  existant relit aussi `cancel_requested` dans la MÊME requête — pas un
  sondage séparé) + `LeaseHeartbeat.cancel_requested` (nouveau
  `threading.Event`). `task_queue.mark_cancelled(lease)` (nouveau, fencé
  comme le reste).
- `worker.py` : nouvelle fonction `_handle_real_cancellation` — tue les
  sous-processus enregistrés (`_kill_subprocesses_for`, déjà existant,
  réutilisé tel quel) AVANT tout nettoyage (l'ordre compte : le process
  doit être mort avant qu'on touche aux fichiers qu'il écrit encore), pose
  `status='cancelled'`, puis appelle un hook optionnel par type de tâche
  (nouveau registre `TASK_CANCEL_HOOKS`, fusionné depuis les deux modules
  de handlers comme `TASK_HANDLERS`). Câblé à deux endroits : (1) dans la
  boucle principale, dès que le heartbeat détecte `cancel_requested` ; (2)
  immédiatement à la prise d'une tâche déjà annulée alors qu'elle était
  encore `queued` (jamais démarrée dans ce cas).
- Deux hooks, un par domaine, avec des politiques de nettoyage
  DÉLIBÉRÉMENT différentes : `clipper_task_handler.handle_clipper_analysis_cancelled`
  (statut `CANCELLED` posé sur la source, **aucun fichier supprimé** — tout
  ce qui a déjà été produit, raw/lowres/audio/tranches Gemini, reste
  disponible pour un futur `/retry`, même principe qu'un échec transitoire ;
  aucun crédit consommé, ce point n'est jamais atteint puisque
  `db_record_success` n'est jamais appelé sur une annulation) ;
  `video_download_task_handler.handle_video_download_cancelled` (statut
  `CANCELLED` + **suppression du dossier partiel** — un téléchargement
  annulé n'a aucune notion de reprise, contrairement à une analyse).
- Déclencheurs ajoutés : `routers/video.py:delete_job` détecte maintenant
  une tâche active sur la file (`task_queue.get_latest_task_for_entity`)
  et pose `cancel_requested` au lieu d'agir directement en mémoire (ce qui
  aurait été une course avec le worker) — ne supprime jamais la ligne
  `orphee_jobs` tout de suite dans ce cas, pour que le SSE voie l'état
  `cancelled` se poser proprement. Nouvel endpoint
  `POST /clipper/sources/{id}/cancel` (l'équivalent clipper demandé —
  n'existait pas du tout avant) : même logique, ne supprime jamais la
  source.

Fichiers créés/modifiés : `app/task_queue.py` (+`ProgressReporter`,
`mark_cancelled`, `_heartbeat_sync_with_cancel_check`,
`LeaseHeartbeat.cancel_requested`), `app/job_store.py`
(+`set_progress_reporter`, `update_job` reflète la progression),
`app/worker.py` (+`_handle_real_cancellation`, `TASK_CANCEL_HOOKS`,
détection à la boucle principale ET à la prise), `app/clipper_task_handler.py`
(+hook d'annulation), `app/video_download_task_handler.py` (+hook
d'annulation, pose le `ProgressReporter`), `app/routers/video.py`
(`delete_job` détecte la tâche active, `_sse_generator` enrichi +
LISTEN/NOTIFY pour ce chemin), `app/routers/clipper.py` (nouvel endpoint
`cancel_source_analysis`). Aucune migration (toutes les colonnes
nécessaires existaient déjà depuis la phase A).

Tests (tous nouveaux) : `test_worker_cancellation.py` (DB réelle,
bout en bout — heartbeat détecte l'annulation, tue le sous-processus
enregistré, appelle le hook, jamais repris ; annulation d'une tâche encore
`queued` ; un hook qui échoue ne fait jamais planter le worker), ajouts
dans `test_task_queue.py` (`_heartbeat_sync_with_cancel_check`,
`mark_cancelled`, `ProgressReporter` — écrit, puis respecte le débit
limité, puis réécrit après l'intervalle), `test_job_store_progress.py`
(le reflet fonctionne même quand le job n'est pas dans la mémoire de ce
process — exactement le cas à corriger), ajouts dans
`test_clipper_task_handler.py` et `test_video_download_task_handler.py`
(les deux hooks), `test_clipper_cancel_endpoint.py` et
`test_video_cancel_endpoint.py` (nouveaux endpoints, propriété/statuts
refusés correctement).

Suite complète : 479 tests, verte sur 3 relances consécutives (les
nouveaux tests manipulent du vrai timing asyncio — vérifié non friable).
Aucune donnée résiduelle après coup (vérifié par comptage direct en base).
Rebuild final refait et revérifié après cet addendum également.

---

## Addendum 3 — bug réel trouvé par un test manuel (2026-11-19)

Ton premier run réel (`clipper_test.py` sur une vraie vidéo YouTube, 900s,
`--no-transcribe`) a coupé net avec `httpx.RemoteProtocolError: peer closed
connection without sending complete message body` côté client, ~1,4s après
la prise par un worker. Logs serveur : `TypeError: Object of type UUID is
not JSON serializable` dans `_sse_generator`, qui a fait planter le flux
SSE (uvicorn coupe la connexion quand le générateur lève).

**Cause** : `db_get_step_history`/`db_get_gemini_runs` renvoyaient les
lignes PostgreSQL brutes (`id`/`source_id` en `uuid.UUID`, les timestamps
en `datetime`) directement dans la réponse SSE — `_sse_event` sérialise
avec un `json.dumps` NU, qui ne sait pas encoder ces deux types
(contrairement aux routes JSON normales, auto-encodées par FastAPI). Bug
introduit à la tâche 1 (exposition admin de `step_history`/`gemini_runs`),
jamais remarqué car tous les tests existants utilisaient des dicts déjà
"propres" (timestamps déjà en chaînes) plutôt que de vraies lignes
Postgres — exactement le genre d'écart que seul un VRAI run peut révéler.

**Vérifié avant correction** : le worker, lui, a fini le travail
normalement (source `9c9400e6-...` passée à `analyzed`, tâche à `done`,
`attempt=1/3`) — seul le flux SSE qui relaie la progression au client a
cassé, rien de plus grave.

**Correctif** (double, défense en profondeur) :
1. `clipper_store._json_safe_row` (nouveau) — convertit UUID/datetime en
   str/isoformat ; appliqué à la SOURCE dans `db_get_step_history` et
   `db_get_gemini_runs`.
2. Réappliqué une seconde fois dans `_source_view` (sur `step_history` et
   sur chaque ligne avant `_gemini_run_view`) — pour que la vue elle-même
   ne redépende jamais silencieusement d'un appelant qui l'aurait oublié.
3. Même classe de bug trouvée par relecture (pas encore déclenchée en
   pratique) dans le repli DB de `routers/video.py:_sse_generator` ajouté
   à l'addendum 2 : `created_at`/`updated_at` d'`orphee_jobs` y sont aussi
   de vrais `datetime` — corrigé de la même façon (isoformat explicite).

Tests (nouveaux) : `test_clipper_sse_json_safety.py` (reproduit EXACTEMENT
la forme d'une vraie ligne Postgres — `uuid.uuid4()`/`datetime.now()`, pas
des chaînes déjà propres — et vérifie que `json.dumps` ne lève plus),
`test_video_sse_json_safety.py` (même chose côté téléchargement).

Suite complète : 485 tests, verte sur 3 relances consécutives. Rebuild
refait et revérifié. Le run réel qui a révélé le bug a été laissé tel
quel en base (aucune donnée supprimée) : la source a bien terminé
`analyzed`, consultable normalement.

**Leçon à retenir pour la suite** : les mocks de tests pour tout ce qui
finit dans une réponse SSE/JSON doivent utiliser de VRAIES valeurs
Postgres (`uuid.uuid4()`, `datetime.now(timezone.utc)`) plutôt que des
chaînes déjà sérialisées — sinon un bug de sérialisation peut rester
invisible jusqu'au premier run manuel réel, comme ici.
