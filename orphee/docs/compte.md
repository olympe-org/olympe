# Compte de l'utilisateur

Les refus ont la forme `{"detail": {"code", "message", "action"?, …}}`, sauf ceux que le
[catalogue](error_catalogue.md) liste comme « sans code » (dont les `401`) ; un champ invalide au sens du schéma donne
le `422` habituel de FastAPI. Schémas exacts : [openapi.json](openapi.json).

## Accès, connexion et mot de passe

| Route | Corps → réponse | Erreurs |
|---|---|---|
| `POST /access-requests` (public) | `{email, link?}` → `201 {email, requested_at}` | `409 ACCESS_ALREADY_REQUESTED`, `422 ACCESS_EMAIL_INVALID`, `429 RATE_LIMITED` |
| `POST /auth/login` | `username` accepte aussi l'adresse mail, si **un seul** compte l'utilise. Garder le `username` de la réponse | `401` |
| `POST /auth/password/forgot` (public) | `{email}` → `202 {message}`, identique que le compte existe ou non | `422 EMAIL_INVALID`, `429` |
| `POST /auth/password/reset` (public) | `{token, new_password}` → `{message}` ; déconnecte tout | `404 ACCOUNT_LINK_INVALID`, `422 PASSWORD_TOO_WEAK` |
| `POST /me/password` | `{current_password, new_password}` → `{access_token}` : **remplacer le jeton** ; les autres appareils sont déconnectés | `403 PASSWORD_INCORRECT`, `422 PASSWORD_TOO_WEAK` |
| `GET` / `PATCH /me/profile` | `{display_name}` → `{username, display_name, email, password_changed_at}` (`null` = inconnu) | |
| `POST /me/email` | `{email, password}` → `202` ; l'adresse change après confirmation | `403`, `422`, `429` |
| `POST /auth/email/confirm` (public) | `{token}` | `404 ACCOUNT_LINK_INVALID`, `409 EMAIL_ALREADY_USED` |

Après 5 mots de passe faux sur un compte depuis une même adresse (`LOGIN_MAX_FAILURES`), la connexion est bloquée 3 min
(`429 LOGIN_TEMPORARILY_BLOCKED` `{retry_after_seconds}`), même avec le bon mot de passe. Un identifiant inconnu compte
de la même façon. Les mails sont décrits dans [mails.md](mails.md).

Les liens des mails mènent aux pages `/reset-password?token=` et `/confirm-email?token=` du front.

## Appareils et sessions

| Route | Réponse |
|---|---|
| `GET /me/sessions` | `{items: [{id, user_agent, created_at, last_seen_at, current}], current_listed}` (`false` avec un jeton d'avant les sessions) |
| `DELETE /me/sessions/{id}` | `204` ; `404 SESSION_NOT_FOUND` |
| `DELETE /me/sessions` | `204` ; déconnecte **aussi** cet appareil |

Chaque connexion crée une session, et les adresses signées portent celle qui les a obtenues : déconnecter un appareil
coupe aussitôt ses adresses. Restent accessibles après cette déconnexion :
- avec une **connexion d'avant les sessions** : ses adresses jusqu'à leur expiration (`storage_media_url_ttl_hours`,
  6 h), et son jeton jusqu'à `JWT_EXPIRE_HOURS` (72 h). « Déconnecter tous les appareils » ou un changement de mot de
  passe coupe tout ;
- un **flux** `/tracking/stream` déjà ouvert (la session n'est vérifiée qu'à l'ouverture) et un transfert commencé ;
- les **liens de partage**, publics par nature, qui se révoquent à part.

## Préférences, crédits et statistiques

| Route | Contenu |
|---|---|
| `PATCH /me/settings` | `theme` (`dark`, `light`, `auto`), `subtitle_language`, `accent_color` (`yellow`, `white`, `pink`, `blue`), `notifications` `{task, browser, expiry, news}` (partiel). `browser` est appliqué par le front ; le back n'envoie aucun mail `news` ; `expiry` ne concerne que les clips et montages |
| `GET /me/credits/history?limit&offset` | `{total, items: [{id, action, label, detail, credits, balance_after, created_at}]}` ; actions `analysis`, `bonus_grant`, `bonus_removal`. Les mouvements antérieurs à la migration 86 ont `balance_after: null` |
| `GET /me/credits/history.csv` | CSV UTF-8 avec BOM, séparateur `;`, avec le jeton de connexion |
| `GET /me/stats?period=all\|30d` | un clip est un montage issu d'un moment, un montage est un autre rendu (`ranking` s'il a un classement) ; les vidéos dont le fichier a disparu comptent ; `storage` est l'état actuel ; `average_seconds` vaut `null` sans clip |
| `GET /me/stats/activity?days=7\|30\|90` | `{days, timezone, series: [{date, clips, montages, downloads, analyses}]}` |

## Archive des données

| Route | Réponse |
|---|---|
| `GET /me/data-export` | `{request: null \| {id, status, requested_at, ready_at, expires_at, size_bytes, estimated_size_bytes, progress, error}}` |
| `POST /me/data-export` `{password}` | `202`, `status: "queued"` |
| `POST /me/data-export/download-url` | `{url, expires_at}` : à ouvrir **tout de suite** (5 min), sans l'enregistrer ni l'envoyer |
| `GET /me/data-export/{export_id}/file?token=` | le ZIP, seulement par l'adresse ci-dessus |

États : `queued`, `preparing`, `ready`, `failed`, `expired`. `size_bytes` n'est connu qu'à `ready` ;
`estimated_size_bytes` et `progress` valent toujours `null` (aucune estimation fiable).

| Erreur | HTTP | Cas |
|---|---|---|
| `PASSWORD_INCORRECT` | 403 | mot de passe faux |
| `RATE_LIMITED` | 429 | plus de 10 essais de mot de passe en une heure |
| `SESSION_REQUIRED` | 409 | jeton d'avant les sessions : se reconnecter |
| `DATA_EXPORT_ALREADY_REQUESTED` | 409 | une demande est en cours |
| `DATA_EXPORT_TOO_SOON` | 429 | moins de 24 h après une archive réussie (`retry_at`), ou 3 demandes en 24 h |
| `DATA_EXPORT_NOT_FOUND` | 404 | rien demandé |
| `DATA_EXPORT_NOT_READY` | 409 | pas prête, ou échouée (`export_status`) |
| `DATA_EXPORT_EXPIRED` | 410 | expirée ou disparue |
| (sans code) | 403 | adresse invalide, expirée, d'un autre compte, ou session fermée |

Codes d'échec : `EXPORT_FAILED`, `EXPORT_DISK_FULL`, `EXPORT_LEGACY_REQUEST` (demande enregistrée avant la migration
91 : aucune archive ni mail, hors limites).

- **Accès :** le propriétaire seul, avec sa session. Aucune route admin.
- **Mails :** un à la demande (avec la conduite à tenir si ce n'est pas la personne), un quand l'archive est prête ; ils
  ignorent les réglages de notification et ne contiennent **aucun lien** : la page du compte montre l'état et le bouton.
- **Tâche :** file `video`, 3 essais, reprise après redémarrage. 200 Mo sont réservés ; sans place, elle reste
  `queued`, puis passe en `EXPORT_DISK_FULL` au bout de 24 h. Au-dessus du seuil de blocage du disque, rien n'est préparé.
- **Durée :** 7 jours. Une nouvelle archive réussie remplace l'ancienne. Supprimer le compte la détruit.
- **Journal** (`orphee_data_export_events`) : `requested`, `prepared`, `failed`, `download_url`, `downloaded`,
  `expired`, identifiants seuls.
- **Contenu :** la liste par table et par dossier, avec la raison de chaque exclusion, est dans
  [`export_inventory.py`](../app/account/export_inventory.py). Un test échoue si une table manque ou est mal classée.
  Les **colonnes** sont choisies une à une dans les requêtes : aucune nouvelle colonne n'entre sans y être ajoutée, et
  aucun test ne signale cet oubli.
- **Nettoyage :** jetons, mots de passe, miniatures et chemins sont retirés ; adresses signées, liens de partage et
  adresses de fichiers deviennent `[adresse retirée]` ; les liens d'origine sont gardés. Ce filtre repose sur des
  règles : une forme inconnue d'adresse signée pourrait passer.
- Réglages : `DATA_EXPORT_*` dans `.env.example`.

## Suppression du compte

`DELETE /me/account` `{password}` → `204`. `DELETE /admin/users/{user_id}` suit **le même chemin**
(`app/account/deletion.py`). **Immédiate et irréversible.** Erreurs : `403`, `404`, `409 ACCOUNT_BUSY` (tâches en cours
ou en attente ; une archive en préparation ne bloque pas), `409 ACCOUNT_DELETION_REFUSED` (compte admin, ou admin ayant
attribué des crédits à d'autres).

**Effacé :** compte, profil, préférences, sessions ; projets, analyses (liens, titres, transcriptions, moments,
textes), scènes, rendus, téléchargements, liens de partage, tâches, historique de crédits, statistiques personnelles ;
fichiers et archive ; la demande d'accès de la même adresse si aucun autre compte ne l'utilise ; les compteurs de débit
du compte. Un dossier impossible à effacer est repris par le nettoyage.

**Conservé :**
- des **totaux mensuels sans identifiant**, écrits dans la même transaction (si la copie échoue, rien n'est effacé) :
  `orphee_clipper_usage_archive`, `orphee_clipper_verify_archive`, `orphee_stats_archive`. Les mois suivent l'heure de
  Paris, sauf pour la première table (périodes de quota). Les statistiques admin globales les additionnent aux comptes
  existants ; `orphee_stats_archive` ne se lit qu'en base ;
- la **preuve** (`orphee_deleted_accounts`) : ancien identifiant, date, `user` ou `admin` ;
- le journal global des coûts d'IA, les compteurs globaux, les journaux d'accès et d'archives (identifiants seuls),
  les journaux du serveur et les sauvegardes.

Les comptes supprimés avant la migration 92 ne sont pas dans ces totaux.
