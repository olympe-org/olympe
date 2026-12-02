# Mise en service d'Orphée

> **Sécurité.** Le code de `origin/main` donne le texte d'un « lien » tel quel à `yt-dlp`, sans contrôle ni `--`, y
> compris sur `GET /jobs/preview`, public : un visiteur peut y glisser une option de la commande ou faire appeler une
> adresse du serveur. (Relu dans `origin/main` ; les deux effets ont été reproduits en local sur une version plus
> récente qui avait le même défaut. La production n'a pas été examinée.) Le code actuel les corrige (voir
> [securite.md](securite.md)). `origin/main` laisse aussi le jeton d'un admin ouvrir les fichiers des autres comptes.
> Un serveur qui exécute ce code reste exposé.

Les commandes se lancent depuis le dossier `olympe`.

## 1. Sauvegarder la base

```bash
docker exec olympe-athena sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > sauvegarde.dump
```

## 2. Voir quelles migrations manquent

Les fichiers de `athena/initdb/` ne sont lus automatiquement qu'à la **création** d'une base. Sur une base existante,
rien n'est appliqué tout seul. Cette requête ne modifie rien :

```bash
docker exec -i olympe-athena sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < orphee/docs/etat_migrations.sql
```

`origin/main` s'arrête à la migration 78 : une base issue de cette version a besoin des migrations **79 à 98**.

## 3. Appliquer, dans l'ordre, **avant** de démarrer le nouveau code

Une à la fois, en s'arrêtant à la première erreur :

```bash
docker exec -i olympe-athena sh -c 'psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
  < athena/initdb/79_orphee_projects.sql
```

| N° | Ajoute | Le retour arrière (`athena/initdb_down/`) **efface** |
|---|---|---|
| 79 | projets | **tous les projets** (les vidéos restent) |
| 80 | épingles, liens de partage | liens de partage, épingles |
| 81 | réglages de l'utilisateur | réglages et leur historique |
| 82 | recherche YouTube | cache et journal des recherches |
| 83 | textes de publication modifiés | les textes modifiés par les utilisateurs |
| 84 | étape la plus avancée d'un projet | cette information |
| 85 | qualité des téléchargements | qualités demandées et obtenues |
| 86 | compte : demandes d'accès, sessions, liens, crédits, préférences | tout le contenu de ces tables et colonnes |
| 87 | retrait de la Bibliothèque, source et miniature | ces informations (les vidéos retirées réapparaîtraient) |
| 88 | **données, facultative** : anciens projets « Télécharger » terminés passés à `done` | rien : il rétablit l'état sauvegardé |
| 89 | état du service, incidents | contrôles et incidents |
| 90 | journal des accès administrateur | ce journal |
| 91 | archive des données d'un compte | journal et états des archives |
| 92 | suppression de compte | **les statistiques conservées des comptes supprimés**, impossibles à recalculer |
| 93 | dimensions des téléchargements | ces dimensions |
| 94 | durée comptée de chaque téléchargement (limite de 3 h) | ces durées |
| 95 | revenu non saisi = `NULL` (le `0` par défaut devient `NULL`, une seule fois) | rien : `NULL` redevient `0` |
| 96 | crédits à la minute : prix gardé par analyse, crédits débités par période | ces deux informations (les soldes ne bougent pas) |
| 97 | **données, une seule fois, facultative si les comptes sont supprimés avant l'ouverture** : crédits des comptes existants × 60 (une analyse valait 1 crédit, elle en vaut 60) | divise par 60 (exact tant qu'aucune analyse n'a été débitée au nouveau prix) |
| 98 | offre d'un compte, crédits gratuits donnés une fois, état de dépassement de stockage | ces informations (les limites et crédits restent) |

Les retours arrière se lancent à la main, **du plus grand numéro au plus petit**. La 88 peut être appliquée plus tard,
ou pas du tout. Les migrations 85, 86, 87, 89, **94**, **96** et **98** sont indispensables à la connexion, à la Bibliothèque et aux
téléchargements ; les autres le sont à leur fonction.

**Vérifié** sur une base PostgreSQL 16 jetable, presque vide : 79 à 93 s'appliquent et se rejouent sans changer la
structure, et les retours arrière de 93 à 79 rendent exactement celle de la migration 78. **Pas essayé sur de vraies
données.** Pour 94 à 98 : application, rejeu et retour arrière vérifiés de la même façon, un `0` saisi après coup reste.

> **Mails : attendre le front.** « Gérer mes mails » mène à `/me?tab=preferences`, que le front ouvre aujourd'hui sur
> l'onglet Général. Ne pas mettre en ligne les mails qui portent ce lien avant sa correction.

## 4. Configuration

- Toutes les variables ajoutées sont **facultatives** : voir `.env.example`, qui donne les défauts.
- Une valeur déjà présente dans un `.env` ou dans un réglage admin l'emporte sur un nouveau défaut. À vérifier :
  `MONTAGE_MAX_CLIPS` (désormais 10, avant 20) et `STORAGE_RENDER_EXPIRY_NOTICE_DAYS` (2, avant 3).
- Plafonds d'IA : `BUDGET_DAILY_CAP_USD=10` et `BUDGET_MONTHLY_CAP_USD=50` du `.env` sont lus **au démarrage** d'Orphée
  (`app/config.py`) : à prendre en compte à la prochaine recréation de `orphee` et `orphee-worker`. Un réglage admin déjà
  enregistré en base l'emporte sur le `.env`.
- `STORAGE_OVERAGE_GRACE_DAYS` (7) : délai entre l'avertissement de dépassement du stockage et la suppression ([offres.md](offres.md)).
- Mails : `RESEND_FROM` (`Vexia <notifications@vexia.studio>`, adresse qui n'est pas une boîte) et `RESEND_REPLY_TO`
  (`contact@vexia.studio`, où arrivent les réponses). Une valeur déjà présente dans le `.env` l'emporte. Les variables
  `RESEND_TEMPLATE_*` éventuelles du `.env` ne sont lues par aucun code.
- `LLM_MODE` : `real` en production ; `fake` pour tester sans appel payant.
- Le port 8001 n'est publié que sur `127.0.0.1` : le public passe par Caddy.
- `API_URL` doit être l'adresse **publique en https** de l'API : les messageries y chargent le logo des mails
  (`GET /mail-assets/…`, voir [mails.md](mails.md)).
- Les dépendances Python ont changé : reconstruire les images.
- La police `orphee/fonts/Apple-Color-Emoji.ttc` est **ignorée par git** : une image construite depuis un clone ne
  l'a pas, et les emojis des titres sortent alors vides, sans erreur. Vérifier sa présence avant de construire.

## 5. Démarrer

Le **worker** doit tourner et servir les files `clipper` et `video`.

```bash
docker compose up -d --build orphee orphee-worker
```

Livrer le front **en même temps** : plusieurs réponses de l'API ont changé (accès admin, Bibliothèque, téléchargements,
compte). Voir [openapi.json](openapi.json) et les documents de référence.

## 5 bis. Sauvegardes et journaux

- `docker-compose.yml` ajoute un bloc `logging` (10 Mo × 5) à chaque service et monte `./backups` dans Sisyphe.
  Sisyphe contient maintenant `backup.sh` : **reconstruire son image** pour que la sauvegarde quotidienne existe :
  `docker compose up -d --build sisyphe`. Les autres services prennent le bloc `logging` à leur prochaine recréation.
- Les sauvegardes sont sur le même disque que la base : voir [conservation.md](conservation.md).
- Essai à la main : `docker exec olympe-sisyphe /backup.sh`, puis `ls -l backups/`.

## 6. Après le démarrage

- **Conservation des téléchargements (48 h).** Au premier passage, le code enregistre la date de mise en service : les
  téléchargements terminés avant gardent leur ancienne échéance. Après un retour en arrière, lire
  [storage.md](storage.md) §12 **avant** de redéployer.
- **Dimensions des anciens téléchargements**, simulation puis écriture :

  ```bash
  docker exec olympe-orphee python3 scripts/backfill_download_dimensions.py
  docker exec olympe-orphee python3 scripts/backfill_download_dimensions.py --apply
  ```

  `--exclude-user NOM` laisse un compte de côté. Seuls les champs vides des fichiers encore présents sont remplis.
- Essayer au moins une connexion, un téléchargement, une analyse et un rendu.
