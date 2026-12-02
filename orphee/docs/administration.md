# Administration et état du service

Schémas exacts : [openapi.json](openapi.json).

## Séparation des accès

Les routes de l'utilisateur ne servent que les données **de son compte**, admin compris : un autre compte répond `404`
(`?user_id=` répond `400 USER_ID_NOT_ALLOWED`). Ce qu'un admin voit des autres passe par `/admin/…`, qui exige un admin
(`403` sinon). `tests/test_access_isolation.py` classe **toutes** les routes : il échoue si une nouvelle n'y figure pas,
ou si une route `/admin/` n'exige pas `require_admin`.

Sur ses propres données, un admin garde les champs réservés (coûts, étapes, tâche) et reste exempté de la limite
quotidienne de rendus et de la limite de recherches YouTube.

## Contenu d'un autre compte

Compte inconnu : `404 USER_NOT_FOUND` ; élément qui n'est pas à `{user_id}` : `404`.

| Route (sous `/admin/users/{user_id}`) | Rôle |
|---|---|
| `GET …/videos`, `GET …/videos/{video_id}` | comme `GET /videos` (sans filtre ni compteur `shared`), avec `share`, `file_url` et `regenerate_url` à `null` |
| `POST …/videos/{video_id}/play-url` | `{url, expires_at}` ; `&download=1` pour télécharger ; `409 VIDEO_NOT_READY` sans fichier |
| `GET …/renders/failed` | rendus **ratés** (`limit`, `offset`), les plus récents d'abord : `{total, items: [{id, title, created_at, finished_at, error, error_code, relaunched_id, relaunched_status, retry: {method, url}}]}` |
| `GET …/tasks` | téléchargements, analyses et rendus en file ou en cours (`ADMIN_TASKS_MAX_ITEMS`, 100) |
| `DELETE …/jobs/{job_id}` | annule ou supprime un téléchargement ; le propriétaire est prévenu par mail |
| `POST …/renders/{id}/cancel`, `/retry`, `/regenerate` ; `DELETE …/renders/{id}/file` | actions sur un rendu ; `retry` garde **la même scène** ; les limites du compte visé s'appliquent |
| `POST …/analyses/{source_id}/cancel`, `/prepare` | annuler, ou préparer à nouveau la vidéo (gratuit) |

`…/tasks` renvoie `{total, items: [{kind, id, title, status, phase, progress, step, message, queue_position,
created_at, cancel_requested, cancel: {method, url}}]}`, sans miniature, adresse de fichier ni contenu. Pour un
téléchargement, `cancel` est le `DELETE` du job : il annule tant qu'il est en cours, et **supprime** la ligne s'il vient
de se terminer ou si son annulation est faite : ne pas le renvoyer automatiquement.

Restent aussi les routes `/admin/clipper/…` (analyses d'un compte, transcriptions d'extraits, coûts, facturation) et
`/admin/storage/…` ([storage.md](storage.md)).

### Adresses signées

Un jeton ordinaire n'ouvre que les ressources de son propriétaire, **même celui d'un admin**. Seules les routes
ci-dessus émettent un jeton admin : pour une seule ressource, valable `ADMIN_MEDIA_URL_TTL_MINUTES` (15), coupé si le
compte n'est plus admin ou si sa session est fermée. Les lectures par ce jeton ne prolongent pas la conservation.

### Journal des accès

`orphee_admin_access_log` (admin, compte visé, ressource, action, date), écrit **avant** la réponse : s'il échoue, rien
n'est montré. Limites : la lecture d'un fichier n'est pas journalisée (c'est l'émission de son adresse qui l'est) ; les
routes `/admin/clipper/…` et `/admin/storage/…` ne le sont pas ; il ne se lit qu'en base et reste après la suppression
d'un compte.

## Annulations

- Une tâche **en file** (nouvel essai en attente compris) est annulée immédiatement, avec le même nettoyage que par le
  worker (`app/task_cancel.py`) ; si ce nettoyage échoue, le worker le fait ensuite.
- Une tâche **en cours** est marquée (`cancel_requested: true`). La réponse dit « Annulation demandée » même si elle
  arrive trop tard.
- **Une annulation tardive ne défait rien** : une analyse débitée ou terminée reste `analyzed` ; un téléchargement ou
  un rendu terminé reste `done`, fichier gardé.
- Un seul mail « annulé » par annulation. Les analyses n'en envoient pas ; les rendus n'ont que le bilan du lot.

Un identifiant mal formé répond `404` (`NOT_FOUND`, ou le code de la route).

## Limites d'un compte

`GET /admin/storage/users/{user_id}/limits` → `{user_id, username, storage_quota: {applied_bytes, applied_gb, source,
default_bytes, default_gb}, render_daily_limit: {applied, source, configured, default, admin_exempt}}`.
`source` : `account` (valeur propre, **même 0**) ou `default`. `0` : pas de quota, ou rendus illimités. Un admin n'a pas
de limite de rendus (`applied: 0`, `configured` donne celle qui s'appliquerait) ; le quota de stockage s'applique à lui.
`PUT` sur la même adresse les change.

## Revenus

`GET /admin/metrics` : `money_earned` vaut `null` tant qu'aucun montant n'a été saisi (migration 95) ;
`PATCH /admin/metrics` l'enregistre.

## Offre d'un compte

`GET /admin/users/{id}/offer` → `{offer}` ; `PUT /admin/users/{id}/offer` `{offer: free|creator|pro}` → `204` (`422`, `404 USER_NOT_FOUND`).
Détails, crédits et règle de stockage : [offres.md](offres.md).

## Demandes d'accès

`GET /admin/access-requests` → `{total, items}`.

`DELETE /admin/access-requests/{id}` → `204` : supprime une demande, à tout moment (le compte éventuel reste).
`404 ACCESS_REQUEST_NOT_FOUND`. Les demandes de plus de 6 mois sans compte sont aussi supprimées toutes seules
([conservation.md](conservation.md)).

## État du service

- `GET /status` (public, cache de 30 s). États : `operational`, `degraded`, `down`, `unknown`. Services : `api`,
  `queue`, `analysis`, `render`, `download`, `storage`, avec 30 jours (`days`) et `availability_30d` (part des contrôles
  qui n'étaient pas `down`). **Un jour sans contrôle est `unknown`** : une panne complète de l'API apparaît ainsi.
- `task_durations` : moyenne sur 30 jours (`null` sans donnée) ; `queue_length` : tâches en attente.
- Seules comptent les files que le service exécute (`clipper`, `video`) : une file d'essai ne pèse ni sur
  `queue_length` ni sur les états.
- **« Dégradé » après 15 min d'attente** (`STATUS_QUEUE_WAIT_DEGRADED_SECONDS`) : le service concerné, et `queue` quel
  que soit le type de tâche. Une tâche jamais commencée attend depuis sa création, même remise en file faute de place ;
  une tâche déjà essayée, depuis le moment où elle redevient prête. L'attente due à la limite de tâches simultanées
  par compte compte aussi.
- Incidents : `POST /admin/incidents` `{title, impact, components, status, message}`, puis
  `POST /admin/incidents/{incident_id}/updates` `{status, message}` ; `resolved` clôt (`404 INCIDENT_NOT_FOUND`,
  `409 INCIDENT_CLOSED`). Ces textes sont **publics tels quels** et ne se modifient ni ne s'effacent par l'API.
