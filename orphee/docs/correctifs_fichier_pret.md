# Correctifs : fichier prêt, passage, messages d'erreur

Réponse à `PROMPT_BACK_5_FICHIER_PRET.md`. Ni commité, ni poussé, ni déployé. Aucune migration.

## 1. Un téléchargement terminé répondait `409 … (pending)`

L'API gardait en mémoire le job qu'elle avait créé ; le worker, un autre processus, ne met à jour que
la base. **Cette mémoire est supprimée** : l'état d'un téléchargement vient de la base, et, tant
qu'il n'est pas terminé, de sa tâche de file (`job_store.live_state`). Concernés : le fichier, la
suppression et l'annulation, `GET /auth/me` et `GET /admin/users` (`active_jobs`). Supprimer un
téléchargement terminé par la route admin n'envoie plus le mail « annulé ».

**Même défaut sur les analyses**, corrigé : `GET /clipper/sources/{id}`,
`GET /clipper/history/{id}` et `POST /clipper/sources/{id}/cancel` lisent la base. Le worker relit
aussi la base au début de chaque tentative d'analyse. Les rendus lisaient déjà la base.

**Suivi `running` → `queued` :** une écriture de progression seule envoyait `status: null`. Le worker
répète maintenant le dernier statut, et une tâche en cours n'est plus affichée en attente. Une tâche
remise en file (nouvel essai) revient normalement à `queued`.

## 2. Un passage livré en vidéo entière

- Si la découpe directe échoue, la vidéo entière est téléchargée puis **découpée sur le serveur**
  (ré-encodage, début exact). Ce repli n'est permis que si la source est connue et dure au plus
  `DOWNLOAD_MAX_FULL_SECONDS` (1 h). Sinon la tâche échoue.
- Quand la découpe directe réussit, le fichier avait 2 s de trop : il est raccourci.
- La durée du résultat est contrôlée : plus longue que demandé (+1 s) = échec, rien n'est livré.
- Début après la fin : échec. Passage qui dépasse la fin : fichier plus court, `duration_seconds`
  donne la durée obtenue.
- `FFMPEG_HTTP_PROXY` n'est utilisé que si `YTDLP_PROXY` est défini.
- Les autres appels avec une plage n'avaient pas ce défaut : les rendus découpent ensuite le
  fichier ; sous-titres et analyses refusent le repli, ou découpent.

## 3. Messages d'erreur

Le texte de yt-dlp reste dans les journaux du serveur.

| Où | Avant | Maintenant |
|---|---|---|
| `POST /clipper/probe`, `POST /clipper/sources` | `422 SOURCE_UNSUPPORTED` avec le texte technique | codes du catalogue, message en français, `action` |
| `GET /jobs/preview`, `POST /jobs/download` (lien illisible) | `502`, `detail` = texte technique | `422` (`502` pour `PLATFORM_BLOCKED`), `detail` = `{code, message, action}` |
| Téléchargement raté : suivi, bibliothèque, mail | texte technique | message en français (code de suivi inchangé : `DOWNLOAD_FAILED`) |

La recherche par lien YouTube utilise les mêmes codes. « Vidéo indisponible » donne maintenant
`SOURCE_UNAVAILABLE` (et non `SOURCE_UNSUPPORTED`), sans nouvel essai. Les échecs enregistrés avant
ce correctif gardent leur ancien texte.
