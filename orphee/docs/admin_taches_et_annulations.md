# Tâches en cours d'un compte (admin), annulations tardives, identifiants mal formés

Ni commité, ni poussé, ni déployé. Aucune migration.

## `GET /admin/users/{user_id}/tasks`

Réservée aux admins, journalisée (`tasks.list`). Les téléchargements, analyses et rendus **en file ou
en cours**, au plus `ADMIN_TASKS_MAX_ITEMS` (100) éléments récents du compte.

`{total, items: [{kind, id, title, status, phase, progress, step, message, queue_position,
created_at, cancel: {method, url}}]}` — `kind` : `download`, `analysis`, `render` ; `status` :
`queued`, `running`. Aucune miniature, adresse de fichier ni contenu. La préparation des fichiers
d'une analyse expirée n'y est pas. Pour un téléchargement, `cancel` est le `DELETE` du job : il annule
tant qu'il est en cours, **et supprime** le téléchargement s'il vient de se terminer.

## Une annulation arrivée trop tard ne défait rien

- **Analyse :** à partir du débit, la fin de l'analyse va au bout (moments enregistrés, `analyzed`,
  mail). Une analyse débitée ou terminée reste `analyzed`.
- **Téléchargement terminé :** reste `done`, fichier gardé. Avant, il était annulé et le fichier effacé.
- **Rendu terminé :** reste `done`.

La demande d'annulation répond « Annulation demandée » même si elle arrive trop tard.

## Identifiant mal formé

Une valeur envoyée qui n'est pas un identifiant répond `404` au lieu de `500` (`NOT_FOUND`, ou le
code propre à la route). Une erreur semblable venant du serveur lui-même reste un `500`.

## Annulation d'une tâche en file, et mails (2026-11-30)

- Une tâche encore **en file** (y compris en attente d'un nouvel essai) passe tout de suite en
  `cancelled`, avec le même nettoyage que par le worker (`app/task_cancel.py`). Si ce nettoyage
  échoue, la tâche retourne en file, marquée, et le worker le fait.
- Une tâche **en cours** est marquée ; `GET /admin/users/{id}/tasks` l'indique avec
  `cancel_requested: true`.
- Un seul mail « annulé » par annulation, même si la demande est répétée. Les annulations d'analyse
  n'envoient aucun mail ; celles de rendu n'ont pas de mail propre (seulement le bilan du lot, envoyé
  une fois).
- `DELETE /admin/users/{id}/jobs/{job_id}` garde son double rôle : sur un téléchargement dont
  l'annulation est terminée, il supprime la ligne.
