# Séparation des accès utilisateur et administrateur

Travail local, au-dessus des lots 1 et 2. Il n'est **ni commité, ni poussé, ni déployé**. Le défaut
reste présent sur tout serveur qui n'a pas ce code.

**Règle appliquée :** les routes de l'utilisateur ne servent que les données de son compte, admin
compris. Un autre compte répond `404`. Ce qu'un admin voit des autres passe par `/admin/...`.

[`openapi.json`](openapi.json) est à jour : 10 routes ajoutées, aucune retirée. Des exemples réels,
obtenus sur l'API locale avec des comptes fictifs, sont dans [`examples/`](examples/).

> **Avant de déployer :** appliquer la migration `90_orphee_admin_access_log.sql`, après celles du
> lot 2. Sans elle, les routes `/admin/users/{id}/…` répondent 500 sans rien montrer.

---

## 1. Ce que le front doit changer

| Avant | Maintenant |
|---|---|
| `GET /videos` d'un admin : les vidéos de **tous les comptes** | Les siennes |
| `GET /videos?user_id=` et `GET /clipper/history?user_id=` | `400 USER_ID_NOT_ALLOWED` |
| Page admin lisant les vidéos d'un compte | Les trois routes `/admin/users/{id}/videos…` (§3) |
| Admin ouvrant le fichier d'un autre via son jeton de connexion ou `file_url` | `POST …/play-url`. Les éléments admin ont `file_url`, `regenerate_url` et `share` à `null` |
| `GET /clipper/sources/{id}` d'un autre : `403` | `404` |
| `DELETE /jobs/{id}` d'un autre : `403`, ou succès pour un admin | `404` pour tous |

---

## 2. Inventaire

L'application avait 142 routes. Elles sont maintenant **toutes classées** dans
`tests/test_access_isolation.py` : un test échoue si une nouvelle route n'y figure pas, ou si une
route `/admin/` n'exige pas `require_admin`.

### Passe-droits retirés

« Avant » a été **mesuré** : les nouveaux tests ont été lancés sur le code d'avant la correction.
A est le propriétaire, B un autre utilisateur.

| Route (sur une donnée de A) | Admin avant | B avant | Après (admin et B) |
|---|---|---|---|
| `GET /videos` sans paramètre | vidéos de tous les comptes | les siennes | les siennes |
| `GET /videos?user_id=`, `GET /clipper/history?user_id=` | accepté | `403` | `400` |
| `GET /videos/{id}` | `200` | `404` | `404` |
| `POST /videos/{id}/play-url` | accès au contrôle de propriété franchi (`409` sur le cas testé) | `404` | `404` |
| `GET /clipper/history/{id}` (lu dans le code et couvert par un ancien test) | `200` | `404` | `404` |
| `GET /clipper/sources/{id}` | `200` | `403` | `404` |
| `POST /clipper/sources/{id}/proxy-url`, `/prepare`, `/cancel` | `200`, `202`, `409` | `404` | `404` |
| `POST /clipper/sources/{id}/retry` | **`500`** | **`500`** | `404` |
| `POST /clipper/moments/{id}/transcribe` | `202` : **transcription payante** lancée, au nom de l'admin | `404` | `404` |
| `GET /clipper/moments/{id}/publication`, `/thumbnail` | `200` | `404` | `404` |
| `GET /montage/renders/{id}`, `/batches/{id}`, `/scenes/{id}`, `/user-presets/{id}` | `200` | `404` | `404` |
| `GET /montage/videos/{id}/file`, `/thumbnail` | `200` (ou `410`) | `404` | `404` |
| `DELETE /montage/videos/{id}/file` | `200` | `404` | `404` |
| `POST /montage/renders/{id}/cancel`, `/retry`, `/montage/videos/{id}/regenerate` | contrôle franchi (`409`, `422`) | `404` | `404` |
| `DELETE /jobs/{id}` | `200` : supprimé | `403` | `404` |
| `GET /tracking/{kind}/{id}` et `/stream` (analyse, rendu, fichiers) | `200` | `404` | `404` |

Passe-droits partagés retirés à la source : `media_access.authorize_file_request` (accès par JWT à
tous les fichiers), `media_tokens.authorize_media_token` (**tout jeton** d'un admin ouvrait tout
fichier), `montage/moments.load_owned_moment` (publication, aperçu, rendu, recadrages),
`montage_renders._owned`.

**Lot 2 :** aucun passe-droit sur les données d'un autre compte n'y a été trouvé. Les listes et les
routes par identifiant du lot 2 sont couvertes par les mêmes tests. Ses nouvelles miniatures et sa
pellicule utilisaient `authorize_file_request` : elles sont corrigées avec lui.

**Identifiants envoyés dans le corps ou la requête** (projet, moment, analyse d'un lot, moment d'une
sélection) : testés, refusés.

### Droits d'admin conservés

Sur **ses propres** données, un admin garde les champs réservés (coûts, étapes, tâche, `user_id`). Il
reste exempté de la limite quotidienne de rendus et de la limite de recherches YouTube pour ses
propres actions.

---

## 3. Routes d'administration

Toutes exigent un admin (`403` sinon). Compte inconnu : `404 USER_NOT_FOUND`. Élément qui n'est pas
à `{user_id}` : `404`.

### Vidéos, en lecture seule

| Route | Réponse | Exemple |
|---|---|---|
| `GET /admin/users/{user_id}/videos` (filtres, tri et pagination de `GET /videos`) | `{total, items, media_expires_at}` | `admin_list.json` |
| `GET /admin/users/{user_id}/videos/{video_id}` | le détail (avec `render` pour un montage) | `admin_detail.json` |
| `POST /admin/users/{user_id}/videos/{video_id}/play-url` | `{url, expires_at}`, ajouter `&download=1` pour télécharger. `409 VIDEO_NOT_READY` sans fichier | `admin_play_url.json` |

Les éléments sont ceux de `GET /videos`, avec `share`, `file_url` et `regenerate_url` à `null`. Les
miniatures sont des adresses signées admin. Lire un fichier par ces adresses **ne compte pas comme un
accès du propriétaire** : sa durée de conservation ne change pas.

### Adresses signées

Un jeton ordinaire n'ouvre que les ressources de son propriétaire, **même celui d'un admin**. Seules
ces routes émettent un jeton marqué `adm`, avec le compte visé (`own`). Il vaut pour **une**
ressource, expire après `ADMIN_MEDIA_URL_TTL_MINUTES` (**15** par défaut) et cesse de fonctionner si
le compte n'est plus admin au moment de la lecture, ou si la session de l'admin est fermée.

### Actions déplacées

| Avant (passe-droit sur la route utilisateur) | Maintenant sous `/admin/users/{user_id}` |
|---|---|
| `DELETE /jobs/{id}` (le propriétaire est prévenu par mail) | `DELETE /jobs/{job_id}` |
| `POST /montage/renders/{id}/cancel` | `POST /renders/{id}/cancel` |
| `POST /montage/renders/{id}/retry` | `POST /renders/{id}/retry` : **même scène**, un admin ne la modifie plus |
| `POST /montage/videos/{id}/regenerate` | `POST /renders/{id}/regenerate` |
| `DELETE /montage/videos/{id}/file` | `DELETE /renders/{id}/file` |
| `POST /clipper/sources/{id}/cancel` | `POST /analyses/{source_id}/cancel` |
| `POST /clipper/sources/{id}/prepare` | `POST /analyses/{source_id}/prepare` (gratuit) |

Une relance par un admin suit désormais **les règles et limites du compte visé**.

**Supprimés sans remplacement, à confirmer :**
- la transcription d'un moment d'autrui (appel payant, enregistré au nom de l'admin) ;
- la lecture par un admin du **détail** d'une analyse d'autrui (étapes, essais Gemini), d'un rendu,
  d'un lot, d'une scène, d'un preset, des textes de publication et du suivi en direct d'autrui. Il
  reste les routes existantes `/admin/clipper/users/{id}/sources` et
  `/admin/clipper/sources/{id}/extract-transcripts`.

### Journal

Table `orphee_admin_access_log` : admin, compte visé, ressource, action, date. Actions :
`videos.list`, `videos.detail`, `videos.play_url`, `jobs.delete`, `renders.cancel`, `renders.retry`,
`renders.regenerate`, `renders.delete_file`, `analyses.cancel`, `analyses.prepare`. La ligne est
écrite **avant** la réponse : si elle échoue, rien n'est montré.

Limites :
- chaque **lecture** d'un fichier ou d'une miniature n'est pas journalisée : c'est l'émission de
  l'adresse (liste, détail, `play-url`) qui l'est ;
- les routes admin qui existaient déjà (`/admin/clipper/…`, `/admin/storage/…`) ne sont **pas**
  journalisées ;
- aucune route ne permet de consulter le journal (lecture en base) ;
- il ne contient que des identifiants et reste après la suppression d'un compte.

---

## 4. Sessions

**Fait.** Les adresses signées portent maintenant la session qui les a obtenues. Déconnecter un
appareil coupe aussitôt ses adresses, y compris celles des listes. Les adresses des autres appareils
continuent de marcher.

Ce qui reste accessible après la déconnexion d'un appareil :
- **Connexion antérieure aux sessions** (jeton sans session) : ses adresses restent valables jusqu'à
  leur expiration (`storage_media_url_ttl_hours`, **6 h** par défaut). Son jeton de connexion ne peut
  pas être fermé seul et expire selon `JWT_EXPIRE_HOURS` (72 h par défaut). « Déconnecter tous les
  appareils » ou un changement de mot de passe coupe tout immédiatement.
- **Adresses émises avant ce déploiement :** même règle, 6 h au plus avec la valeur par défaut.
- **Flux SSE déjà ouvert** (`/tracking/stream`) : la session n'est vérifiée qu'à l'ouverture. Il
  continue d'envoyer les tâches **de ce compte** jusqu'à la fermeture de la connexion.
- **Liens de partage** `/shared/{token}` : ils sont publics par nature et se révoquent à part.
- **Fichier déjà en cours de transfert :** la requête commencée se termine.

---

## 5. Vérifications

**Fait**
- 13 tests avec trois comptes réels (A, B, admin) sur un PostgreSQL jetable : chaque route par
  identifiant répond `404` à B et à l'admin, sans modifier une ligne ni un fichier de A ; les listes
  ne contiennent que les données de l'appelant ; chaque route `/admin/` répond `403` à un
  utilisateur ; les jetons et les sessions se comportent comme décrit.
- Les mêmes tests, lancés sur l’**ancien code**, échouent : au moins 30 appels n’étaient pas refusés par un
  `404`.
- Suite complète : aucune régression. Les 77 échecs de référence dus à l'environnement restent, et
  deux tests de créneaux de la file échouent par intermittence, comme avant. 11 tests existants
  affirmaient le passe-droit : leurs attentes sont inversées.
- 9 appels HTTP sur l'API réelle.

**Non vérifié**
- Rien dans Docker ni sur un serveur déployé, et aucun essai avec le front.
- Les journaux et accès **déjà** faits en production : ce travail ne dit pas si un admin a consulté
  les données d'autrui avant la correction.
- Les journaux du serveur (fichiers), qui peuvent contenir des adresses signées dans les URL des
  requêtes : non examinés.
- Les caches ou copies côté navigateur.
- `GET /youtube/search` et le flux `/tracking/stream` ne sont pas appelés par le test des listes (le
  flux est testé par sa fonction d'alimentation).
