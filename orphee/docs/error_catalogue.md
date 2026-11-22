# Catalogue d'erreurs clipper (orphee)

Brief phase B, tâche 3, 2026-11-18. Toute erreur métier du clipper est une
`ClipperError` (`app/services/clipper_errors.py`), traduite en JSON par
`to_dict()` : `{ "code": ..., "message": ..., "action"?: ... }`. Les
endpoints HTTP y ajoutent `source_id`/`job_id` selon le contexte, et le
statut HTTP via `_HTTP_STATUS_FOR_CODE` (`app/routers/clipper.py`).

`error_kind` (colonne `orphee_tasks.error_kind`, pour la file) :
- **transient** — retenter la même tâche a une vraie chance de réussir
  (réseau, fichier corrompu à régénérer, service IA momentanément surchargé).
- **permanent** — retenter la même requête échouera à nouveau tant que
  l'utilisateur (ou un admin) ne change rien.

| Code | HTTP | error_kind | Message utilisateur (FR) | Action suggérée | Déclencheur |
|---|---|---|---|---|---|
| `SOURCE_PRIVATE` | 422 | permanent | Cette vidéo est privée. | — | yt-dlp : vidéo privée |
| `SOURCE_UNSUPPORTED` | 422 | permanent | Cette vidéo n'est plus disponible. / Ce lien n'est pas pris en charge. | — | yt-dlp : vidéo supprimée, URL non reconnue, live en cours |
| `PLATFORM_BLOCKED` | 502 | transient | La plateforme bloque l'accès pour le moment. / 403 / 429. | Réessaie plus tard. | yt-dlp : blocage anti-bot, rate-limit plateforme |
| `RANGE_REQUIRED` | 422 | permanent | — (vidéo trop longue, une plage est obligatoire) | Indique un début/fin. | validation de la plage demandée |
| `VIDEO_TOO_LONG` | 422 | permanent | — (dépasse `CLIPPER_MAX_ANALYSIS_SECONDS`) | Réduis la plage. | validation de la plage demandée |
| `RANGE_UNSUPPORTED_PLATFORM` | 502 | permanent | Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme. | Télécharge la vidéo entière, ou réessaie. | `--download-sections` refusé par la plateforme |
| `QUOTA_EXCEEDED` | 429 | permanent | Plus de crédits d'analyse IA disponibles (quota + bonus épuisés). | Attends la période suivante, ou demande un bonus. | `db_get_quota_and_remaining` |
| `AI_UNAVAILABLE` | 503 | transient | Service IA temporairement surchargé (429), ou timeout. | Réessaie plus tard. | Gemini/Whisper : rate-limit, timeout (`GEMINI_CALL_TIMEOUT_SECONDS`/`WHISPER_CALL_TIMEOUT_SECONDS`) |
| **`PROVIDER_BILLING_EXHAUSTED`** *(nouveau, tâche 3)* | 503 | **permanent** | Solde {provider} épuisé : service suspendu en attente d'un réarmement par l'équipe. | Réessaie plus tard. | Gemini/Whisper : 402. Arme le disjoncteur de facturation (bloque toute **nouvelle** analyse), une seule alerte admin, jamais réarmé automatiquement — voir `/admin/clipper/billing-status`. |
| **`BUDGET_CAP_REACHED`** *(nouveau, tâche 3)* | 503 | **permanent** | Plafond budgétaire journalier/mensuel de l'IA atteint. | Réessaie demain / le mois prochain. | Dépense réelle globale (Gemini + verify + Whisper, `orphee_global_cost_log`) ≥ `BUDGET_DAILY_CAP_USD`/`BUDGET_MONTHLY_CAP_USD` (0 = désactivé). Une alerte admin dédupliquée par fenêtre (`BUDGET_CAP_ALERT_DEDUP_SECONDS`). Les tâches déjà lancées finissent toujours. |
| `RENDER_FAILED` | (statut du rendu) | transient | Le rendu vidéo a échoué. | Relance le rendu. | Montage : ffmpeg en échec, ou sortie refusée par ffprobe (format, durée, piste audio). Détail technique dans les logs seulement. |
| `SOURCE_FILE_CORRUPT` | 422 *(corrigé, tâche 3 — absent avant)* | transient | Fichier vidéo/audio corrompu ou incomplet. | Automatique : régénéré au prochain /retry. | ffmpeg : "moov atom not found", fichier vide/tronqué (`ffmpeg.ensure_valid_media`) |
| `INTERNAL` | 500 | transient | Erreur interne inattendue. | Contacte le support si ça persiste. | Repli générique — seulement quand aucune cause connue n'est identifiable (bug, erreur non classée) |

## Montage (moteur de scène JSON, 2026-11-19)

Voir `orphee/docs/montage_scene_v1.md`. Mêmes `{code, message, action?}`.

| Code | HTTP | error_kind | Message utilisateur (FR) | Action suggérée | Déclencheur |
|---|---|---|---|---|---|
| `SCENE_INVALID` | 422 | — (refusé avant toute tâche) | La scène contient N erreur(s). | Corrige les champs indiqués puis renvoie la scène. | Validation (`montage/validation.py`) : `errors: [{path, message}]` (chemin type `timeline[2].slots[0].crop`) ; envoi groupé : `items: [{index, moment_id, errors}]`, rien n'est lancé. |
| `SOURCE_UNAVAILABLE` | 422 | — | Contenu … introuvable. | — | Aperçu/lancement : contenu clipper inexistant ou d'un autre compte. |
| `RENDERS_DISABLED` | 503 | — | Les rendus sont temporairement suspendus par l'équipe. | Réessaie plus tard. | Réglage admin `kill_switch_renders` (les rendus déjà en file sont mis en pause, sans tentative consommée). |
| `RENDER_LIMIT_REACHED` | 429 | — (refusé avant toute tâche) | Limite de N rendu(s) par jour atteinte (X déjà lancé(s) aujourd'hui, Y demandé(s)). Le compteur se remet à zéro à HH:MM (heure de Paris). | Il te reste K rendu(s) aujourd'hui : relance avec moins d'extraits, ou réessaie après HH:MM. | Réglage `render_daily_limit` (global, surcharge par utilisateur ; 0 = illimité, défaut). Un lot est refusé EN ENTIER. Corps : `limit`, `used`, `requested`, `resets_at`. Comptes admin exemptés. |
| `VIDEO_FILE_EXPIRED` | 410 | — | Cette vidéo n'est plus sur le serveur (expirée ou retirée pour faire de la place). | Régénère-la : POST /montage/videos/{id}/regenerate. | Lecture/téléchargement du fichier d'une vidéo dont `file_status` ≠ `available` (expirée, retirée du serveur, supprimée). Corps : `file_status`. |
| `SOURCE_FILES_EXPIRED` | 409 | — | La vidéo n'est plus gardée sur le serveur : elle sera préparée à nouveau à ta prochaine ouverture. | Appelle POST /clipper/sources/{id}/prepare. | `GET /clipper/sources/{id}/proxy` sur une source dont proxy/audio ont expiré (48 h sans accès). |
| `SUBTITLES_FAILED` | (statut du rendu) | **permanent** | La préparation des sous-titres a échoué. | Relance le rendu sans sous-titres, ou contacte le support si le problème persiste. | Montage : erreur de code ou de donnée pendant la transcription, la traduction ou la génération ASS (jamais un service IA indisponible : `AI_UNAVAILABLE`, `BUDGET_CAP_REACHED`…). Non retentée : la traceback est dans `worker.log`. Whisper et la traduction sont en cache par extrait (clé à la milliseconde), une relance ne repaye pas. |
| `DOWNLOAD_FAILED` | (suivi) | — | message brut du job | — | Suivi unifié d'un téléchargement simple en échec (`/tracking/download/{id}`). |

Les traductions de sous-titres (`services/translate.py`) suivent les codes IA
existants : `AI_UNAVAILABLE`, `PROVIDER_BILLING_EXHAUSTED` (402 -> disjoncteur
de facturation), `BUDGET_CAP_REACHED` (vérifié au lancement du rendu et avant
chaque appel).

## Disjoncteurs et plafonds (tâche 2 et 3) — distincts du catalogue ci-dessus

Ces deux mécanismes ne produisent pas de `ClipperError` orientée utilisateur
au sens propre (ils bloquent le **lancement**, pas une tâche en cours) mais
suivent le même contrat `{code, message, action}` :

- **Disjoncteur Pi/proxy résidentiel** (`task_queue.RESOURCE_PI_DOWNLOAD`) —
  n'est jamais vu par l'utilisateur final : une tâche bloquée par ce
  disjoncteur est remise en file (`TaskRequeueWithoutAttempt`) sans jamais
  échouer ni consommer de tentative. Visible admin via
  `task_queue.get_circuit_breaker_state("pi_download")`.
- **Disjoncteur de facturation** et **plafonds budgétaires** — vus par
  l'utilisateur au moment du LANCEMENT (`POST /clipper/sources`,
  `POST /clipper/sources/{id}/retry` si un nouveau coût serait engagé) via
  `PROVIDER_BILLING_EXHAUSTED`/`BUDGET_CAP_REACHED` ci-dessus
  (`app/services/budget.py:assert_launch_allowed`).

## Visibilité admin (jamais côté utilisateur)

`error` brut (message technique complet, avant traduction FR) et
`error_code` sont toujours persistés côté `orphee_tasks`/
`orphee_clipper_sources` pour le diagnostic admin — jamais renvoyés tels
quels à l'utilisateur, qui ne voit que le message FR du tableau ci-dessus.
`/admin/clipper/billing-status` expose en plus : l'état du disjoncteur de
facturation, la dépense réelle du jour/du mois vs. les plafonds configurés,
et l'état du disjoncteur Pi.

## Projets, Mes vidéos, partage, recherche YouTube, textes de publication (2026-11-22)

Voir `orphee/docs/projects.md`. Mêmes `{code, message, action?}` ; `PROJECT_INVALID` et
`PUBLICATION_INVALID` ajoutent `errors: [{path, message}]`, `PROJECT_CONFIRMATION_REQUIRED`
ajoute `impacts` et `kept`, `SEARCH_*` ajoutent `retry_after_seconds`.

| Code | HTTP | Message utilisateur (FR) | Action proposée | Déclencheur |
|---|---|---|---|---|
| `PROJECT_NOT_FOUND` | 404 | Projet / Source / Sélection introuvable. | — | Identifiant inconnu ou d'un autre compte (admin compris). |
| `PROJECT_INVALID` | 422 | Le contenu envoyé est invalide. | Corrige les champs indiqués puis renvoie la requête. | État d'étape, scène en cours, passages, plage d'analyse, nom vide, changement de type sans sens (`type`). |
| `PROJECT_ARCHIVED` | 409 | Ce projet est archivé. | Restaure-le (`POST /projects/{id}/restore`) pour le modifier. | Modification d'un projet archivé, ou lancement rattaché à lui. |
| `PROJECT_LIMIT_REACHED` | 409 | Limite atteinte (projets, sources ou sélections). | Archive ou termine d'anciens projets / Retire une source / Retire une sélection. | `PROJECT_MAX_PER_USER`, `PROJECT_MAX_SOURCES`, `PROJECT_MAX_SELECTIONS`. |
| `PROJECT_REVISION_CONFLICT` | 409 | Ce projet a été modifié ailleurs depuis ta dernière sauvegarde. | Recharge le projet (`GET /projects/{id}`) puis refais ta modification. | `revision` envoyée ≠ révision courante. Corps : `revision`. |
| `PROJECT_CONFIRMATION_REQUIRED` | 409 | Texte prêt à afficher, ex. « Changer de vidéo va retirer tes 3 passages. Ton style de montage est conservé. Continuer ? » | Demande confirmation à l'utilisateur, puis renvoie la requête avec `?confirm=true`. | Changer ou retirer une source qui a des passages ou une analyse, ou changer la plage d'une source déjà analysée, sans `?confirm=true`. L'aperçu sans erreur est `?confirm=false`. |
| `VIDEO_NOT_FOUND` | 404 | Vidéo introuvable. | — | Identifiant inconnu ou d'un autre compte. |
| `VIDEO_NOT_READY` | 409 | Le fichier de cette vidéo n'est plus sur le serveur. | Régénère la vidéo (`POST /videos/{id}/regenerate`). | Épingle, partage ou lecture d'une vidéo expirée, évincée ou supprimée. |
| `PIN_LIMIT_REACHED` | 409 | Tu as déjà N vidéos épinglées (maximum M). | Désépingle une vidéo pour en épingler une autre. | Réglage admin `storage_max_pinned_videos`. Corps : `limit`, `used`. |
| `SHARE_LINK_INVALID` | 404 | Ce lien de partage n'est plus valable (expiré ou révoqué). | Demande un nouveau lien à son auteur. | `/shared/{token}` : jeton inconnu, expiré ou révoqué. |
| `SHARE_VIDEO_UNAVAILABLE` | 410 | Cette vidéo n'est plus disponible. | Demande à son auteur de la régénérer. | Lien valable mais fichier expiré, évincé ou supprimé. Corps : `status`, `title`. |
| `SEARCH_LIMIT_REACHED` | 429 | Tu as lancé N recherches cette heure-ci. | Réessaie dans N min, ou colle directement le lien de la vidéo. | Réglage admin `youtube_search_user_limit_per_hour` (0 = illimité, admins exemptés) ; seules les recherches réelles comptent, pas le cache. Corps : `retry_after_seconds` (+ en-tête `Retry-After`). |
| `SEARCH_UNAVAILABLE` | 503 | La recherche YouTube est momentanément indisponible. | Réessaie dans quelques minutes, ou colle directement le lien de la vidéo. | Pi/proxy injoignable (disjoncteur ouvert ou échec de connexion récent), délai dépassé, ou yt-dlp en échec, sans entrée de cache utilisable (avec une entrée périmée, elle est servie avec `stale: true`). Corps : `retry_after_seconds`. |
| `PUBLICATION_INVALID` | 422 | Le texte de publication est invalide. | Corrige les champs indiqués puis renvoie la modification. | Titre vide ou > 100 caractères, hashtag avec espace ou > 100 caractères, plus de 8 hashtags, texte complet (description + hashtags + crédits) > 2 200 caractères. |
