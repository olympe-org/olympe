# Archive automatique des données d'un compte

Travail local, au-dessus des lots 1, 2, de la séparation des accès et de la suppression de
`max_jobs`. Il n'est **ni commité, ni poussé, ni déployé**.

- [`openapi.json`](openapi.json) : à jour (2 routes ajoutées, `POST /me/data-export` modifiée).
- [`examples/`](examples/) : réponses réelles de l'API et du **worker**, en `LLM_MODE=fake`, avec un
  compte fictif ; le contenu et le `LISEZ-MOI.txt` d'un ZIP réellement téléchargé.
- **Migration** : `91_orphee_data_export_archive.sql`, à appliquer après 90, avant de démarrer ce
  code. Le **worker** doit tourner et servir la file `video`.

---

## 1. Ce que le front doit changer

1. `POST /me/data-export` exige maintenant `{password}`.
2. Les états sont `queued`, `preparing`, `ready`, `failed`, `expired` (`requested` n'existe plus).
3. Pour télécharger : `POST /me/data-export/download-url`, puis ouvrir l'adresse reçue **tout de
   suite** (5 minutes). Ne pas l'enregistrer ni l'envoyer par mail.
4. Ces actions demandent une connexion avec session. Avec un jeton d'avant les sessions :
   `409 SESSION_REQUIRED`, il faut se reconnecter.
5. Le mail « archive prête » n'a **aucun lien** : il invite à se connecter. La page du compte doit
   donc montrer l'état et le bouton de téléchargement.

## 2. Contrat

| Route | Réponse |
|---|---|
| `GET /me/data-export` | `{request: null \| {id, status, requested_at, ready_at, expires_at, size_bytes, estimated_size_bytes, progress, error}}` : la dernière demande |
| `POST /me/data-export` `{password}` | `202`, même forme, `status: "queued"` |
| `POST /me/data-export/download-url` | `{url, expires_at}` |
| `GET /me/data-export/{export_id}/file?token=` | le ZIP (`attachment`, `Cache-Control: no-store`). Seulement par l'adresse ci-dessus |

`size_bytes` n'est connu qu'à `ready`. `estimated_size_bytes` et `progress` valent **toujours
`null`** : aucune estimation fiable n'existe. `error` (état `failed`) : `{code, message, action}`.

| Erreur | HTTP | Cas |
|---|---|---|
| `PASSWORD_INCORRECT` | 403 | mot de passe faux |
| `RATE_LIMITED` | 429 | plus de 10 essais de mot de passe en une heure |
| `SESSION_REQUIRED` | 409 | jeton sans session |
| `DATA_EXPORT_ALREADY_REQUESTED` | 409 | une demande est en cours |
| `DATA_EXPORT_TOO_SOON` | 429 | moins de 24 h après une archive réussie (`retry_at`), ou 3 demandes en 24 h |
| `DATA_EXPORT_NOT_FOUND` | 404 | rien demandé |
| `DATA_EXPORT_NOT_READY` | 409 | pas encore prête, ou échouée (`export_status`) |
| `DATA_EXPORT_EXPIRED` | 410 | expirée ou disparue |
| (sans code) | 403 | adresse invalide, expirée, d'un autre compte, ou session fermée |

Codes d'échec : `EXPORT_FAILED`, `EXPORT_DISK_FULL`, `EXPORT_LEGACY_REQUEST`.

**Anciennes demandes :** la migration les passe en `failed` avec `EXPORT_LEGACY_REQUEST`, garde leur
ancien état en base et ne déclenche **ni archive ni mail**. Elles ne comptent pas dans les limites.

## 3. Fonctionnement

- **Sécurité :** seul le propriétaire, avec sa session. **Aucune route admin.** L'adresse signée est
  liée à la session et à cette archive. Un jeton admin est refusé.
- **Mails :** un à la demande (avec le conseil à suivre si ce n'est pas la personne), un quand elle
  est prête. Ils partent quels que soient les réglages de notification, et sans aucun lien.
- **Fond et reprise :** une tâche de la file, 3 essais. Après un redémarrage, elle reprend et efface
  le fichier incomplet. Une demande dont la tâche est morte passe en `failed`.
- **Disque :** 200 Mo réservés avant de commencer. Sans place, la demande reste `queued` ; au bout de
  24 h elle passe en `failed` (`EXPORT_DISK_FULL`) et peut être redemandée. Au-dessus du seuil de
  blocage du disque, **aucune archive n'est préparée**.
- **Durée :** 7 jours, puis le fichier est effacé. Une nouvelle archive réussie remplace l'ancienne.
  Le nettoyeur efface aussi tout fichier sans demande.
- **Suppression du compte :** l'archive est détruite. Une archive en préparation ne bloque pas la
  suppression.
- **Journal** (`orphee_data_export_events`) : `requested`, `prepared`, `failed`, `download_url`,
  `downloaded`, `expired`. Identifiants seuls ; il reste après la suppression du compte.
- **Mémoire :** les listes sont lues par curseur et écrites au fur et à mesure. Les transcriptions
  d'analyse sont chargées **une analyse à la fois** (un fichier chacune). Les moments d'une analyse
  et les sources d'un projet sont chargés par analyse et par projet.

Réglages : `DATA_EXPORT_TTL_DAYS` (7), `DATA_EXPORT_URL_TTL_MINUTES` (5),
`DATA_EXPORT_MIN_INTERVAL_HOURS` (24), `DATA_EXPORT_MAX_PER_DAY` (3), `DATA_EXPORT_MAX_ATTEMPTS` (3),
`DATA_EXPORT_MAX_WAIT_HOURS` (24), `DATA_EXPORT_RESERVED_MB` (200),
`DATA_EXPORT_PASSWORD_TRIES_PER_HOUR` (10).

## 4. Inventaire

La liste exacte, table par table et dossier par dossier, avec la raison de chaque exclusion, est dans
[`../../app/account/export_inventory.py`](../../app/account/export_inventory.py). Un test échoue si
une table de la base n'y figure pas, si une table annoncée incluse n'est jamais lue, ou si une table
exclue l'est.

Le test vérifie les **tables**. Les **colonnes** sont choisies une à une dans les requêtes : une
nouvelle colonne n'entre pas dans l'archive sans être ajoutée. Aucun test ne signale cet oubli.

**Nettoyage de toutes les valeurs**, y compris dans les réglages libres enregistrés par le front :
les clés de jetons, mots de passe, miniatures et chemins sont retirées. Les adresses signées, les
liens de partage, les adresses de l'API, les adresses de fichiers média et celles contenant un
identifiant de connexion deviennent `[adresse retirée]`. Les liens d'origine (YouTube, Twitch,
TikTok…) sont gardés. Ce filtre repose sur des règles : une forme d'adresse signée inconnue pourrait
passer. Il peut aussi retirer un lien légitime, par exemple un lien direct vers un `.mp4` saisi par
la personne.

**Pages des vidéos :** `{APP_URL}/library/{id}`, comme demandé et comme dans le front. Le reste du
back (mails, partage) écrit encore `/videos/{id}`, que le front redirige.

---

## 5. Points à faire confirmer par un juriste

Je ne tranche aucun de ces points. Colonne « aujourd'hui » : ce que fait le code.

| Sujet | Aujourd'hui |
|---|---|
| **Fichiers vidéo, audio, miniatures et pellicules** | absents. La personne récupère elle-même les vidéos encore disponibles. Les vidéos expirées ou retirées ne sont plus récupérables |
| Coûts internes et jetons d'IA (analyses, extraits, traductions, périodes d'usage) | exclus |
| Réponses brutes de l'IA (`orphee_clipper_gemini_runs`, colonnes brutes des analyses) | exclues |
| Notes internes du modèle sur les moments (raison, ce que la vérification a vu, descriptions de bornes) | exclues |
| Historique des étapes, messages d'erreur bruts et avertissements des analyses, messages des rendus | exclus (les codes d'erreur sont inclus) |
| **Journaux du serveur** (peuvent citer le compte, et des URL avec une adresse signée de courte durée) | exclus |
| Champs d'administration du compte (rôle, quota d'espace et limite de rendus propres au compte, `max_jobs`, version de jeton) | exclus |
| Motif et auteur des ajustements de crédits | exclus (quantité et date incluses) |
| Journal des consultations du compte par un administrateur | exclu |
| Réglages globaux modifiés par un administrateur (si le compte en est l'auteur) | exclus |
| File de tâches, réservations, créneaux, limites de débit, sauvegarde de migration | exclus |
| Miniatures distantes et adresses signées trouvées dans les données | retirées |
| **Transcriptions de vidéos de tiers** (paroles d'autres personnes) et textes dérivés | **inclus** |
| Recherches de vidéos faites par la personne | incluses |
| Demandes d'accès retrouvées par la seule adresse mail (une adresse posée par un admin n'est pas vérifiée) | incluses |
| Journaux conservés après suppression du compte (archives, consultations admin) : identifiants seuls | conservés, sans durée limite |

---

## 6. Vérifications

**Fait**
- `tests/test_data_export.py`, 31 tests sur un PostgreSQL réel et jetable. Comptes A, B et admin : B
  et l'admin ne peuvent ni voir ni télécharger ; aucune donnée d'un autre compte dans l'archive de A.
  Des **pièges** placés dans les données de A (empreinte, jetons, adresses signées, chemins, coûts,
  erreurs brutes) sont tous absents. Aucun fichier média. Expiration, suppression du compte (aussi
  pendant l'écriture), compte vide, vidéo retirée et expirée, disque presque plein, échec et reprise,
  5 000 lignes, anciennes demandes (migration appliquée deux fois et retour arrière).
- Un parcours réel avec l'API et le worker : demande, préparation, téléchargement du ZIP.
- Les trois nouvelles routes sont classées dans le test des accès.
- Suite complète : 1537 réussis, 2 ignorés, aucun échec nouveau ; les 77 échecs restants viennent de
  l'environnement local.

**Non vérifié**
- Aucun mail réellement envoyé (envoi intercepté) ni rendu HTML.
- Le redémarrage est **simulé** en base : aucun worker n'a été tué en cours d'écriture.
- Le disque plein est **simulé**.
- Aucun très gros compte : ni mémoire ni durée mesurées sur de longues transcriptions.
- La réservation de 200 Mo est un forfait, pas une mesure.
- Rien dans Docker, aucun essai avec le front.
