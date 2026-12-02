# Catalogue d'erreurs clipper (orphee)

Brief phase B, tâche 3, 2026-11-18. Toute erreur métier du clipper est une
`ClipperError` (`app/services/clipper_errors.py`), traduite en JSON par
`to_dict()` : `{ "code": ..., "message": ..., "action"?: ... }`. Les
endpoints HTTP y ajoutent `source_id`/`job_id` selon le contexte, et le
statut HTTP via `STATUS_BY_CODE` (`app/http_errors.py`).

`error_kind` (colonne `orphee_tasks.error_kind`, pour la file) :
- **transient** — retenter la même tâche a une vraie chance de réussir
  (réseau, fichier corrompu à régénérer, service IA momentanément surchargé).
- **permanent** — retenter la même requête échouera à nouveau tant que
  l'utilisateur (ou un admin) ne change rien.

| Code | HTTP | error_kind | Message utilisateur (FR) | Action suggérée | Déclencheur |
|---|---|---|---|---|---|
| `SOURCE_PRIVATE` | 422 | permanent | Cette vidéo est privée. | — | yt-dlp : vidéo privée |
| `SOURCE_UNSUPPORTED` | 422 | permanent | Ce lien n'est pas pris en charge. / Impossible de lire cette vidéo. | Vérifie le lien. | URL non reconnue, lien illisible, live en cours |
| `SOURCE_UNAVAILABLE` | 422 | permanent | Cette vidéo est introuvable. / n'est plus disponible. / n'est pas disponible. / a été supprimée. | Vérifie le lien. | yt-dlp : vidéo supprimée ou indisponible, page 404. Vaut pour `/clipper/probe`, `/clipper/sources`, `/jobs/preview`, `/jobs/download` |
| `PLATFORM_BLOCKED` | 502 | transient | La plateforme ne répond pas ou bloque l'accès pour le moment. / 403 / 429. | Réessaie plus tard. | Blocage anti-bot, rate-limit, plateforme ou proxy injoignable |
| `RANGE_REQUIRED` | 422 | permanent | — (vidéo trop longue, une plage est obligatoire) | Indique un début/fin. | validation de la plage demandée |
| `VIDEO_TOO_LONG` | 422 | permanent | — (dépasse `CLIPPER_MAX_ANALYSIS_SECONDS`) | Réduis la plage. | validation de la plage demandée |
| `RANGE_UNSUPPORTED_PLATFORM` | 502 | permanent | Le téléchargement d'une plage de cette vidéo n'est pas possible pour le moment sur cette plateforme. | Télécharge la vidéo entière, ou réessaie. | `--download-sections` refusé par la plateforme |
| `INSUFFICIENT_CREDITS` | 402 | permanent | Cette analyse coûte {cost} crédits et il t'en reste {balance}. Champs en plus : `cost`, `balance`. | Choisis une plage plus courte, ou ajoute des crédits. | lancement d'une analyse (`POST /clipper/sources`) ; remplace `QUOTA_EXCEEDED` |
| `AI_UNAVAILABLE` | 503 | transient | Service IA temporairement surchargé (429), ou timeout. | Réessaie plus tard. | Gemini/Whisper : rate-limit, timeout (`GEMINI_CALL_TIMEOUT_SECONDS`/`WHISPER_CALL_TIMEOUT_SECONDS`) |
| **`PROVIDER_BILLING_EXHAUSTED`** *(nouveau, tâche 3)* | 503 | **permanent** | Solde {provider} épuisé : service suspendu en attente d'un réarmement par l'équipe. | Réessaie plus tard. | Crédits ou limite de dépense épuisés chez Gemini ou OpenAI (détail : `erreurs_ia_et_alertes.md`). Arme le disjoncteur de facturation (bloque toute **nouvelle** analyse), un mail admin à chaque ouverture, jamais réarmé automatiquement — voir `/admin/clipper/billing-status`. |
| **`BUDGET_CAP_REACHED`** *(nouveau, tâche 3)* | 503 | **permanent** | Plafond budgétaire journalier/mensuel de l'IA atteint. | Réessaie demain / le mois prochain. | Dépense réelle globale (Gemini + verify + Whisper, `orphee_global_cost_log`) ≥ `BUDGET_DAILY_CAP_USD`/`BUDGET_MONTHLY_CAP_USD` (0 = désactivé). Un mail admin à 80 % et un au plafond, une fois par jour / par mois (voir `erreurs_ia_et_alertes.md`). Les tâches déjà lancées finissent toujours. |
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
| `REGENERATION_IN_PROGRESS` | 409 | « Une régénération de cette vidéo est déjà en cours. » | Attends qu'elle se termine, ou annule-la. | Seconde demande de régénération (ou `/retry` à l'identique) tant qu'une est demandée, en file ou en cours. Corps : `regeneration_id`, `null` pendant la création de la première. |
| `VIDEO_REPLACED` | 409 | « Cette vidéo a déjà été régénérée. » | Utilise la nouvelle vidéo. | Régénérer ou retirer une vidéo déjà remplacée. Corps : `regenerated_id`. |
| `PROJECT_CONFIRMATION_REQUIRED` | 409 | Texte prêt à afficher, ex. « Changer de vidéo va retirer tes 3 passages. Ton style de montage est conservé. Continuer ? » | Demande confirmation à l'utilisateur, puis renvoie la requête avec `?confirm=true`. | Changer ou retirer une source qui a des passages ou une analyse, ou changer la plage d'une source déjà analysée, sans `?confirm=true`. L'aperçu sans erreur est `?confirm=false`. |
| `VIDEO_NOT_FOUND` | 404 | Vidéo introuvable. | — | Identifiant inconnu ou d'un autre compte. |
| `VIDEO_NOT_READY` | 409 | Le fichier de cette vidéo n'est plus sur le serveur. | Régénère la vidéo (`POST /videos/{id}/regenerate`). | Épingle, partage ou lecture d'une vidéo expirée, évincée ou supprimée. |
| `PIN_LIMIT_REACHED` | 409 | Tu as déjà N vidéos épinglées (maximum M). | Désépingle une vidéo pour en épingler une autre. | Réglage admin `storage_max_pinned_videos`. Corps : `limit`, `used`. |
| `SHARE_LINK_INVALID` | 404 | Ce lien de partage n'est plus valable (expiré ou révoqué). | Demande un nouveau lien à son auteur. | `/shared/{token}` : jeton inconnu, expiré ou révoqué. |
| `SHARE_VIDEO_UNAVAILABLE` | 410 | Cette vidéo n'est plus disponible. | Demande à son auteur de la régénérer. | Lien valable mais fichier expiré, évincé ou supprimé. Corps : `status`, `title`. |
| `SEARCH_LIMIT_REACHED` | 429 | Tu as lancé N recherches cette heure-ci. | Réessaie dans N min, ou colle directement le lien de la vidéo. | Réglage admin `youtube_search_user_limit_per_hour` (0 = illimité, admins exemptés) ; seules les recherches réelles comptent, pas le cache. Corps : `retry_after_seconds` (+ en-tête `Retry-After`). |
| `SEARCH_UNAVAILABLE` | 503 | La recherche YouTube est momentanément indisponible. | Réessaie dans quelques minutes, ou colle directement le lien de la vidéo. | Pi/proxy injoignable (disjoncteur ouvert ou échec de connexion récent), délai dépassé, ou yt-dlp en échec, sans entrée de cache utilisable (avec une entrée périmée, elle est servie avec `stale: true`). Corps : `retry_after_seconds`. |
| `PUBLICATION_INVALID` | 422 | Le texte de publication est invalide. | Corrige les champs indiqués puis renvoie la modification. | Titre vide ou > 100 caractères, hashtag avec espace ou > 100 caractères, plus de 8 hashtags, texte complet (description + hashtags + crédits) > 2 200 caractères. |

## Lot 2 : téléchargements, compte, bibliothèque, état du service

Même forme `{code, message, action?}`. Aucun n'a d'`error_kind` : refus immédiats, sans tâche.

| Code | HTTP | Message utilisateur (FR) | Déclencheur |
|---|---|---|---|
| `RATE_LIMITED` | 429 | Trop de demandes. Réessaie dans un instant. / Beaucoup de demandes en ce moment. | `GET /jobs/preview` : 20 par minute et par adresse, 2 lectures à la fois |
| `ACCESS_LINK_INVALID` | 422 | Ce lien n'est pas accepté. Colle une adresse en https://, ou un pseudo. | `POST /access-requests` : lien en `javascript:`, `data:`, `vbscript:` ou `file:` |
| `PASSAGE_INCOMPLETE` | 400 | Indique à la fois le début et la durée du passage, ou aucun des deux. | `POST /jobs/download` |
| `RANGE_REQUIRED` | 400 | Cette vidéo dépasse 1 h, ou sa durée est inconnue. | `POST /jobs/download` sans passage (sauf Instagram de durée inconnue) |
| `PASSAGE_INVALID` | 400 | Ce passage n'est pas valide. | Début illisible ou négatif, durée nulle ou négative |
| `PASSAGE_TOO_LONG` | 400 | Un passage dure 1 h au maximum. | Durée demandée > `DOWNLOAD_MAX_FULL_SECONDS`. Corps : `limit_seconds` |
| `PASSAGE_OUT_OF_RANGE` | 400 | Le début du passage (X) dépasse la fin de la vidéo (Y). | Début ≥ durée annoncée par la plateforme. Corps : `source_duration_seconds` |
| `DOWNLOAD_TOTAL_DURATION_REACHED` | 409 | Tes téléchargements en cours ou en attente totalisent X : avec celui-ci (Y), ils dépasseraient 3:00:00. | `POST /jobs/download` et régénération. Corps : `limit_seconds`, `active_seconds`, `requested_seconds` |
| `DOWNLOAD_LIMIT_REACHED` | 409 | Tu as déjà N téléchargements en cours ou en attente (maximum M). | `POST /jobs/download` |
| `ACCESS_ALREADY_REQUESTED` | 409 | Une demande existe déjà pour cette adresse. | Demande d'accès |
| `ACCESS_REQUEST_NOT_FOUND` | 404 | Cette demande n'existe pas (ou plus). | `DELETE /admin/access-requests/{id}` |
| `ACCESS_EMAIL_INVALID` / `EMAIL_INVALID` | 422 | Cette adresse mail n'est pas valide. | Demande d'accès / mot de passe oublié, nouvelle adresse |
| `RATE_LIMITED` | 429 | Trop de tentatives (ou de demandes). Réessaie dans une heure. | Routes publiques, nouvelle adresse |
| `LOGIN_TEMPORARILY_BLOCKED` | 429 | Trop de mots de passe incorrects. Réessaie dans N min. | `POST /auth/login` : 5 échecs sur un compte depuis une adresse (`retry_after_seconds`) |
| `PASSWORD_INCORRECT` | 403 | Mot de passe incorrect. | Confirmation par mot de passe |
| `PASSWORD_TOO_WEAK` | 422 | Le mot de passe doit faire au moins N caractères (et 72 octets au plus). | Nouveau mot de passe |
| `ACCOUNT_LINK_INVALID` | 404 | Ce lien n'est plus valable (déjà utilisé ou expiré). | Réinitialisation, confirmation d'adresse |
| `EMAIL_ALREADY_USED` | 409 | Cette adresse est déjà utilisée par un autre compte. | Confirmation d'adresse |
| `SESSION_NOT_FOUND` | 404 | Appareil introuvable. | Déconnexion d'un appareil |
| `DATA_EXPORT_ALREADY_REQUESTED` | 409 | Une demande d'archive est déjà en cours. | Mes données |
| `ACCOUNT_BUSY` | 409 | Des tâches sont en cours ou en attente sur ce compte. | Suppression du compte (par son titulaire ou un admin) |
| `ACCOUNT_DELETION_REFUSED` | 409 | Un compte administrateur ne se supprime pas depuis cette page. / Ce compte a attribué des crédits à d'autres comptes : il ne peut pas être supprimé. | Suppression du compte / `DELETE /admin/users/{id}` |
| `SOURCE_NOT_FOUND` | 404 | Analyse introuvable. | Projet depuis une analyse, pellicule |
| `SOURCE_NOT_ANALYZED` | 409 | Seule une analyse terminée peut devenir un projet. | Projet depuis une analyse |
| `SOURCE_NOT_READY` | 409 | La vidéo de cette analyse n'est pas encore prête. | Pellicule |
| `SOURCE_FILES_EXPIRED` | 410 | Message des fichiers expirés. | Pellicule |
| `FILMSTRIP_FAILED` | 500 | Impossible de préparer les images de cette vidéo. | Pellicule |
| `STATUS_UNAVAILABLE` | 503 | L'état du service est momentanément indisponible. | `GET /status` |
| `INCIDENT_NOT_FOUND` / `INCIDENT_CLOSED` | 404 / 409 | Incident introuvable. / Cet incident est déjà clos. | Incidents (admin) |

## Accès (routes utilisateur / administration)

| Code | HTTP | Message utilisateur (FR) | Déclencheur |
|---|---|---|---|
| `USER_ID_NOT_ALLOWED` | 400 | Cette route ne donne que tes propres vidéos (ou analyses). | `user_id` sur `GET /videos` ou `GET /clipper/history` |
| `USER_NOT_FOUND` | 404 | Compte introuvable. | Routes `/admin/users/{user_id}/…` |

## Archive des données d'un compte

| Code | HTTP | Message utilisateur (FR) | Déclencheur |
|---|---|---|---|
| `SESSION_REQUIRED` | 409 | Reconnecte-toi pour continuer. | Archive avec un jeton sans session |
| `DATA_EXPORT_ALREADY_REQUESTED` | 409 | Une archive est déjà en préparation. | Demande |
| `DATA_EXPORT_TOO_SOON` | 429 | Une archive vient d'être préparée. / Trop de demandes d'archive aujourd'hui. | Demande |
| `DATA_EXPORT_NOT_FOUND` / `DATA_EXPORT_NOT_READY` / `DATA_EXPORT_EXPIRED` | 404 / 409 / 410 | Aucune archive demandée. / L'archive n'est pas disponible. / Cette archive a expiré. | Téléchargement |
| `EXPORT_FAILED` / `EXPORT_DISK_FULL` / `EXPORT_LEGACY_REQUEST` | (état `failed`) | L'archive n'a pas pu être préparée. / L'espace du serveur manque. / Ancienne demande non produite. | Préparation |

## Refus sur les vidéos, les rendus, les analyses et l'administration

Même forme `{code, message, action?}`, sans `error_kind`.

| Code | HTTP | Message utilisateur (FR) | Déclencheur et corps |
|---|---|---|---|
| `VIDEO_NOT_FINISHED` | 409 | La vidéo n'est pas encore prête. / Seul un téléchargement terminé… / Seule une vidéo terminée… | Lecture, suppression du fichier ou régénération avant la fin. `status` |
| `VIDEO_FILE_PRESENT` | 409 | Cette vidéo est toujours sur le serveur : télécharge-la. | Régénérer une vidéo dont le fichier existe |
| `VIDEO_FILE_ALREADY_REMOVED` | 409 | Le fichier de cette vidéo n'est déjà plus sur le serveur. | Supprimer un fichier absent. `file_status` |
| `SOURCE_URL_MISSING` | 409 | L'adresse d'origine de cette vidéo n'a pas été conservée. | Régénérer un ancien téléchargement |
| `FILE_DELETION_FAILED` | 500 | Le fichier n'a pas pu être supprimé, réessaie. | Suppression d'un fichier ou retrait d'une vidéo |
| `RENDER_NOT_ACTIVE` | 409 | Ce rendu n'est pas en cours. | Annuler un rendu fini. `status` |
| `RENDER_IN_PROGRESS` | 409 | Ce rendu est encore en cours. | `/retry` d'un rendu non fini. `status` |
| `CLIPPER_NOT_ENABLED` | 403 | Fonctionnalité clipper non activée pour ton compte. | `POST /clipper/sources` |
| `ANALYSIS_ALREADY_RUNNING` | 409 | Une analyse est déjà en cours, impossible d'en lancer une nouvelle. | `POST /clipper/sources`. `source_id`, `status` |
| `ANALYSIS_IN_PROGRESS` | 409 | L'analyse de cette source est encore en cours. | `POST /clipper/sources/{id}/prepare`. `status` |
| `ANALYSIS_NOT_ACTIVE` | 409 | Cette analyse n'est pas en cours. / Aucune tâche en cours à annuler pour cette source. | Annulation. `status` |
| `RANGE_INVALID` | 400 | début et fin ensemble / fin après début / fin dans la vidéo | Plage d'analyse de `POST /clipper/sources` |
| `ADMIN_ONLY` | 403 | Accès réservé aux administrateurs. | Toute route d'administration |
| `USERNAME_TAKEN` | 409 | Le nom d'utilisateur 'X' est déjà pris. | `POST` et `PATCH /admin/users` |
| `NOTHING_TO_UPDATE` | 400 | Aucun champ à mettre à jour. | `PATCH /admin/users/{id}` vide |

**Sans code** (simple phrase dans `detail`) : les `401` de connexion et de session, les `404` « introuvable » ou
« indisponible » des anciennes routes, les liens de lecture refusés (`403`), `416`, et quelques `400` des routes de
réglages et de coûts réservées aux administrateurs.
