# Suppression de la limite `max_jobs`

Travail local, **ni commité, ni poussé, ni déployé**. Aucune donnée n'est supprimée ni modifiée, et il
n'y a **aucune migration**. Un serveur sans ce code continue de retirer des fichiers.

## Ce qui est supprimé
- **Après chaque téléchargement :** le retrait des fichiers les plus anciens au-delà de `max_jobs`
  (`db_cleanup_max_jobs`, et sa requête `list_available_jobs`).
- **`PATCH /admin/users/{id}` avec un `max_jobs` plus bas :** il effaçait le dossier **et la ligne** des
  téléchargements en trop. Il enregistre maintenant la valeur, sans autre effet.

## Ce qui protège encore le stockage

| Protection | Retire un fichier ? |
|---|---|
| Durée de conservation (téléchargements : 48 h, `storage_download_ttl_days` ; rendus : 30 jours, `storage_render_ttl_days`) | oui, sauf épinglé |
| Quota d'espace par compte (2 Go, `storage_user_quota_gb`, surcharge par compte) | oui, les plus anciens, **jamais avant 24 h**, jamais un épinglé ni un fichier lu dans les 15 dernières minutes. Il ne refuse aucun téléchargement : le dépassement est toléré |
| Purge d'urgence (disque au-dessus de 75 %) | oui, jamais un épinglé ni un fichier récent (`storage_eviction_min_age_hours`, 24 h) |
| Réservation d'espace et seuil de blocage (85 %, marge de 3 Go) | non : **les nouvelles tâches attendent** dans la file |
| Limite de téléchargements en file (10 par compte) | non : refuse le suivant |

**Nouveau plancher :** le quota protège un fichier **au moins 24 h**, même si le réglage admin
`storage_eviction_min_age_hours` est plus bas. Une valeur plus haute s'applique. La purge d'urgence,
elle, suit le réglage : un admin qui le descend raccourcit aussi cette protection-là.

**Conséquence :** pendant 24 h, un compte peut dépasser son quota sans limite en octets. Ce qui borne
alors le disque, c'est la réservation avant chaque tâche et le seuil de blocage. Quand le seuil est
atteint, les tâches de **tous les comptes** attendent. L'espace réservé est une **estimation**
(30 Mo par minute × 1,5, et 10 minutes si la durée est inconnue) : un fichier réel plus gros peut la
dépasser. Elle n'a pas été recalibrée sur de vrais téléchargements 1080p.

## Tout ce qui utilise encore `max_jobs`

| Où | Quoi | Effet |
|---|---|---|
| Base | colonne `orphee_users.max_jobs` (`40_orphee.sql`, défaut 1) | conservée, avec ses valeurs |
| `GET /auth/me` | renvoie `max_jobs` | aucun |
| `GET /admin/users`, et le détail d'un compte | renvoient `max_jobs` | aucun |
| `POST /admin/users` | accepte `max_jobs` (défaut 1) et l'enregistre | aucun |
| `PATCH /admin/users/{id}` | accepte `max_jobs` et l'enregistre | aucun |

Plus aucune règle ne lit cette valeur. Les tâches déjà en file qui la contiennent fonctionnent : elle
est ignorée. Ces champs d'API et la colonne pourront être retirés **après** le front (la colonne
seulement avec votre accord, car cela efface ses valeurs).

## Ce que le front doit retirer (`hephaistos/src`, lu sans modification)

| Fichier | À faire |
|---|---|
| `pages/user/AccountCards.tsx` | La jauge « utilisés / `max_jobs` » (`max`, `used`, `atMax`, `quotaPercent`) n'a plus de sens. Pour l'espace : `GET /montage/storage` (`used_bytes`, `quota_bytes`, `quota_exceeded`) |
| `pages/admin/UserDialog.tsx`, `pages/admin/userForm.ts` | Le champ de saisie et sa valeur par défaut |
| `pages/admin/UserRow.tsx` | La mention « max N jobs », le champ dans le formulaire et la mise à jour de la session |
| `pages/Admin.tsx` | `max_jobs` envoyé à la création |
| `store/authSlice.ts` | `maxJobs` et sa copie dans `localStorage` |
| `components/LoginCard.tsx`, `AdminRoute.tsx`, `ProtectedRoute.tsx` | La transmission de `maxJobs` |
| `utils/api/auth.ts`, `utils/api/admin.ts` | Les types et la valeur de repli |
| `mocks/handlers/auth.ts`, `mocks/handlers/admin.ts` | Les fausses données |
| `types/api/openapi.d.ts` | À régénérer (les champs y restent tant que l'API les expose) |

**Envoi groupé :** la réserve écrite dans le retour du lot 2 est levée. Une fois ce back déployé, le
front peut envoyer plusieurs téléchargements d'un coup, jusqu'à `download.max_active_per_user`.

Les fichiers **déjà** retirés par l'ancienne limite ne reviennent pas : ils restent « retirés du
serveur » et se régénèrent.

## Vérifications
- `tests/test_download_keep.py`, 6 tests sur base réelle jetable, avec la vraie pipeline et un faux
  yt-dlp : 5 téléchargements envoyés ensemble avec `max_jobs = 1` gardent leurs fichiers ; le quota
  n'en retire aucun à 23 h ; un réglage à 0 h ne raccourcit pas la protection ; après 24 h, seuls les
  plus anciens non épinglés partent, sans qu'une ligne disparaisse ; la durée de conservation
  s'applique toujours ; compte hors quota et disque simulé plein : la purge ne prend rien de récent ni
  d'épinglé, les réservations sont refusées et la tâche attend.
- Sans le plancher de 24 h, le test correspondant échoue.
- Suite complète : aucune régression. Deux anciens tests, qui vérifiaient la limite supprimée, sont
  remplacés.

**Non vérifié :** aucun vrai téléchargement ; le disque est **simulé**, il n'a pas été rempli ; rien
dans Docker.
