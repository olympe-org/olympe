# TikTok en H.264, vidéo Instagram de durée inconnue

Réponse à `PROMPT_BACK_6_PLATEFORMES.md`. Ni commité, ni poussé, ni déployé. Aucune migration.

## TikTok

Pour un **téléchargement simple** en vidéo : le H.264 est pris d'abord, même en résolution plus basse
que celle demandée ; `quality` dit ce qui a été obtenu. Le fichier H.264 **avec filigrane** n'est pas
dans ce choix. Sans autre H.264, le choix est l'ancien : la vidéo se télécharge (souvent en HEVC) et
le worker écrit `[download] TikTok sans H.264 job=…`. L'audio, les analyses et les rendus ne
changent pas.

## Instagram

Sans passage et **sans durée annoncée**, la vidéo entière est acceptée. Les autres plateformes
gardent leur règle.

| Garde-fou | Réglage (défaut) |
|---|---|
| Taille sur le disque pendant le téléchargement | `DOWNLOAD_UNKNOWN_MAX_MB` (500) |
| Temps de téléchargement | `DOWNLOAD_UNKNOWN_TIMEOUT_SECONDS` (600) |
| Durée mesurée sur le fichier | `DOWNLOAD_MAX_FULL_SECONDS` (3600) |

La taille est contrôlée toutes les 0,5 s : elle peut être un peu dépassée avant l'arrêt. L'arrêt tue
yt-dlp et ses sous-processus. Un refus supprime le dossier et n'est **pas** relancé. La durée mesurée
est enregistrée dans `duration_seconds` (bibliothèque, statistiques, compteurs, miniature). Le quota
par compte se compte en octets. La réservation de disque vaut deux fois la limite de taille.

Réponse vide d'Instagram : `PLATFORM_BLOCKED`, « Instagram n'a pas renvoyé la vidéo. Réessaie dans
quelques instants. »

## Erreurs de `POST /jobs/download`

Les deux `400` avaient un `detail` en texte. Ils ont maintenant `{code, message, action?}`, pour
**toutes les plateformes**, avec le même statut : `PASSAGE_INCOMPLETE` et `RANGE_REQUIRED`.

## Identifiant invalide

`GET /clipper/sources/undefined` et les autres routes `/clipper` d'une analyse ou d'un moment ne
répondent plus `500` à un identifiant invalide (`404` pour les deux adresses essayées en réel).
