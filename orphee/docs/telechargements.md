# Téléchargements

Conservation, quota et espace disque : [storage.md](storage.md). Régénération et Bibliothèque : [projects.md](projects.md).

## Lancer

`POST /jobs/download` accepte `quality` : `"1080p"` (défaut), `"720p"` ou `"audio"` (MP3). La réponse ajoute
`requested_quality` et `quality` (`null` tant que le fichier n'existe pas).

- **Plusieurs à la fois**, jusqu'à `download.max_active_per_user` (`GET /montage/config`, 10) ; au-delà,
  `409 DOWNLOAD_LIMIT_REACHED` `{limit, active}`. Aucun fichier n'est retiré à cause d'un **nombre** de téléchargements.
- **Une vidéo :** `download.max_full_seconds` (1 h) au plus, entière ou en passage. Au-delà, ou si la durée est
  inconnue, un passage est obligatoire (`RANGE_REQUIRED`) ; début et durée vont ensemble (`PASSAGE_INCOMPLETE`) ; un
  passage plus long est refusé (`PASSAGE_TOO_LONG`), de même qu'un début après la fin (`PASSAGE_OUT_OF_RANGE`) ou une
  valeur illisible (`PASSAGE_INVALID`).
- **Une liste :** les téléchargements en file ou en cours d'un compte totalisent `download.max_total_seconds` (3 h,
  `DOWNLOAD_MAX_TOTAL_SECONDS`) au plus, sinon `409 DOWNLOAD_TOTAL_DURATION_REACHED`
  `{limit_seconds, active_seconds, requested_seconds}`. **Les admins ne sont pas exemptés** (comme pour la limite de 10).
  Chaque téléchargement compte pour : la durée du passage (réduite à ce qui reste de la vidéo), sinon celle de la
  vidéo ; **durée inconnue** (Instagram) : le maximum d'une vidéo, 1 h. Ce poids est fixé au lancement.
- **Sonde :** `POST /clipper/probe` donne `requires_range` (règle de l'**analyse**) et `download_requires_range`
  (règle du téléchargement).
- **Aperçu** `GET /jobs/preview`, public et limité (voir [securite.md](securite.md)).

## Qualité et dimensions

- La qualité obtenue vient du **petit côté** du fichier (une vidéo 1080×1920 est en `1080p`) : la meilleure sous la
  demande, ou celle au-dessus s'il n'y en a aucune en dessous. `media_type` vaut `video` ou `audio`.
- `width` et `height` sont **celles de l'affichage** (une rotation d'un quart de tour les échange) ; `null` pour un MP3,
  avant la fin ou si la mesure échoue. La forme des pixels (vidéo anamorphique) est ignorée. Elles figurent dans la
  Bibliothèque, le partage, les vues admin, l'archive des données et le suivi.
- Rattrapage des anciens fichiers : [deploiement.md](deploiement.md).

## Progression et nouveaux essais

- `progress` va de 0 à 1, plafonne à 0,95 jusqu'à la fin, et reste `null` tant que yt-dlp n'imprime aucun pourcentage
  (possible pendant tout un **passage** coupé par ffmpeg). Elle ne recule pas **pendant un essai** ; un nouvel essai
  repart de zéro.
- **Pas de nouvel essai** si la source est privée, indisponible ou non prise en charge, ni après un refus (trop lourde,
  trop longue, découpe impossible). Sinon 3 essais au plus, après environ 10 s puis 20 s.
- Entre deux essais : `status: "queued"`, `progress` et `eta_seconds` à `null` ; la phrase est dans `message`, `step` et
  `queue.label` ; `data.retry` vaut `{attempt, max_attempts}`. Annuler arrête les essais.
- `failed` et le mail d'échec n'arrivent qu'après le dernier essai, une fois. Une erreur **après** la réussite (mail,
  nettoyage) ne met pas la vidéo en échec.
- **Worker disparu** au dernier essai : le téléchargement est clos (`failed`), ses fichiers effacés, un mail envoyé
  (aucun pour un reste de plus d'une heure).
- L'état vient toujours de la **base** et, tant que ce n'est pas fini, de la tâche (`job_store.live_state`) : l'API et
  le worker sont deux processus.

## Passage demandé

La vidéo entière n'est **jamais** livrée à la place d'un passage. Si la découpe directe échoue, la source entière est
téléchargée puis découpée sur le serveur, seulement si sa durée est connue et d'au plus `DOWNLOAD_MAX_FULL_SECONDS`.
La durée du résultat est contrôlée (plus longue que demandé, à 1 s près : échec). Un début après la fin est refusé au
lancement ; une tâche déjà en file échoue alors sans rien télécharger ni réessayer. Si la plateforme n'annonce **aucune**
durée, ce cas ne se voit qu'à la découpe et peut finir en échec ordinaire. Un passage qui dépasse la fin donne un
fichier plus court, et `duration_seconds` sa durée réelle.
`FFMPEG_HTTP_PROXY` n'est utilisé que si `YTDLP_PROXY` est défini.

## Particularités des plateformes

**Annoncées** (`supported_sources` de `GET /montage/config`) : YouTube et Twitch. C'est la liste que le front **met en
avant**, pas celle des liens acceptés : TikTok et Instagram le sont aussi, sans être annoncés. Réglage :
`SUPPORTED_SOURCES`. Exception : un lien collé dans la recherche (`GET /youtube/search`) accepte YouTube, Twitch et
TikTok, pas Instagram.

- **TikTok**, téléchargement vidéo : le H.264 est pris d'abord, même en résolution inférieure ; la version H.264 avec
  filigrane est écartée. Sans autre H.264, la vidéo vient souvent en HEVC (journal `TikTok sans H.264`).
- **Instagram** sans passage ni durée annoncée : acceptée, avec des garde-fous : `DOWNLOAD_UNKNOWN_MAX_MB` (500),
  `DOWNLOAD_UNKNOWN_TIMEOUT_SECONDS` (600), durée mesurée au plus `DOWNLOAD_MAX_FULL_SECONDS`. La taille est contrôlée
  toutes les 0,5 s ; un refus efface le dossier et n'est pas relancé. La réservation de disque vaut deux fois la limite.

## Messages d'erreur

L'utilisateur reçoit un message en français et un code du catalogue ([error_catalogue.md](error_catalogue.md)) ; le texte
de yt-dlp reste dans les journaux. Lien illisible : `422` (`502` pour `PLATFORM_BLOCKED`), `detail` =
`{code, message, action}`. Le suivi d'un échec porte le code `DOWNLOAD_FAILED`.
