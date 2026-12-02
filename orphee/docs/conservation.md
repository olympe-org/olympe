# Conservation : traces, journaux et sauvegardes

Décidé avec Anthony le 02/12 (page Confidentialité). Les **données des comptes** (comptes, projets, analyses,
transcriptions, réglages, historique des crédits, liens de partage, totaux mensuels, trace de suppression d'un compte)
sont gardées jusqu'à la suppression du compte : voir [compte.md](compte.md). Seules les **traces** ci-dessous vieillissent.

## 1. Traces en base : 6 mois

Le nettoyeur périodique du worker ([storage.md](storage.md), toutes les 15 min) appelle `app/trace_retention.py`.
Délai : `TRACE_RETENTION_DAYS` (183 jours ; `0` = ne rien supprimer).

| Table | Ce qui part | Contenu |
|---|---|---|
| `orphee_admin_access_log` | lignes de plus de 6 mois | qui a consulté ou fait quoi sur un autre compte (identifiants, action, date) |
| `orphee_admin_settings_audit` | idem | changements de réglages globaux (clé, valeurs, auteur) |
| `orphee_data_export_events` | idem | demande, préparation, téléchargements d'une archive |
| `orphee_account_tokens` | liens **utilisés ou expirés** de plus de 6 mois | hachage du jeton, nouvelle adresse mail éventuelle |
| `orphee_sessions` | appareils **révoqués ou expirés** depuis plus de 6 mois | navigateur (`user_agent`), dates |
| `orphee_youtube_search_log` | lignes de plus de 6 mois | recherches YouTube d'un compte (mots cherchés) |
| `orphee_access_requests` | demandes de plus de 6 mois **sans compte** | adresse mail, lien |

- Une demande d'accès **acceptée** (un compte porte la même adresse) est gardée.
- Un lien encore valable et un appareil encore connecté ne sont jamais supprimés, même anciens.
- `orphee_rate_events` (limites de débit, adresses **hachées**) est déjà vidé au bout de **1 jour**.
- `orphee_status_samples` : 30 jours. `orphee_deleted_accounts` (trace de suppression), `orphee_global_cost_log`
  (historique de dépense) et `orphee_tasks` ne sont **pas** purgés.
- Aucune adresse IP n'est écrite dans ces tables.
- La suppression d'un compte écrit une ligne `accounts.delete` dans `orphee_admin_access_log` : elle part avec les
  autres après 6 mois. La trace qui reste est `orphee_deleted_accounts`.

## 2. Supprimer une demande d'accès à la main

`DELETE /admin/access-requests/{id}` (admin) → `204` sans corps. `404 ACCESS_REQUEST_NOT_FOUND` si l'id n'existe pas
(ou n'est pas un UUID). Marche à tout moment, que la demande ait abouti ou non ; le compte éventuel n'est pas touché.
L'`id` est celui de `GET /admin/access-requests`.

## 3. Sauvegardes de la base : 30 jours

`sisyphe/backup.sh`, lancé par cron chaque jour à 03:30 (heure du conteneur, UTC) : `pg_dump -Fc` dans `./backups/`
(`athena-AAAA-MM-JJ_HHMMSS.dump`, droits 600), puis suppression des fichiers de plus de 30 jours (`BACKUP_KEEP_DAYS`).
Les anciens ne sont effacés **qu'après** une sauvegarde réussie : un échec n'en vide pas le dossier.

> **Ce n'est pas une protection contre la perte du serveur.** Les sauvegardes sont sur le **même disque** que la
> base : disque mort, serveur perdu ou effacé, et elles partent avec. Une copie ailleurs est prévue à l'étape
> suivante (séparation de Vexia et d'Olympe). Un dump contient des données personnelles : le dossier est ignoré par git.

Restaurer (vers une base vide) :

```bash
docker exec -i olympe-athena sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' < backups/athena-….dump
```

## 4. Journaux

- **Docker** : chaque service a `json-file`, 10 Mo × 5 fichiers (`x-logging` de `docker-compose.yml`). C'est un
  garde-fou contre un disque plein, **pas** une garantie de 30 jours : un service bavard tourne plus vite, un service
  calme garde plus. À affiner avec `docker ps -s` ou la taille de `/var/lib/docker/containers/*/*-json.log`.
- **Fichiers d'Orphée** : `app/log_setup.py` copie aussi stdout et stderr dans `/storage/logs`, **hors** de la rotation
  Docker, avec les mêmes lignes (donc les adresses IP). Le fichier est fermé **chaque jour** (et à 10 Mo), et les
  anciens sont supprimés au bout de **30 jours** (`APP_LOG_RETENTION_DAYS`, `0` = pas de limite ; au plus 40
  sauvegardes, `APP_LOG_BACKUP_COUNT`). Cette copie suit donc bien la règle des environ 30 jours, au jour près.
  Les fichiers déjà présents sont nettoyés au premier démarrage du nouveau code.
- **Adresses IP** : uvicorn tourne avec `--proxy-headers --forwarded-allow-ips='*'` et au niveau `info` : chaque requête
  écrit une ligne d'accès avec l'adresse du visiteur **en clair**. Derrière Caddy, c'est l'adresse envoyée dans
  `X-Forwarded-For` (celle du visiteur), pas celle du proxy. *Lu dans le code ; pas vérifié sur un vrai journal.*
- **Adresses mail** : le code n'écrit que des identifiants de compte dans ses messages. Le texte d'erreur renvoyé par
  Resend est imprimé tel quel dans les journaux, et **il n'est pas vérifié** : il pourrait citer l'adresse mail du
  destinataire. À ne pas affirmer le contraire dans la page Confidentialité. Les routes publiques (mot de passe
  oublié) n'impriment pas l'erreur.
- **Caddy** : le `Caddyfile` n'a pas de directive `log` : Caddy 2 n'écrit pas de journal d'accès par défaut, seulement
  ses messages de service. *D'après la documentation de Caddy ; pas vérifié sur le serveur.*
