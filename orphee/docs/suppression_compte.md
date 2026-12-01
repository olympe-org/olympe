# Suppression d'un compte

`DELETE /me/account` (titulaire, avec son mot de passe) et `DELETE /admin/users/{user_id}`
(administrateur) suivent **le même chemin** (`app/account/deletion.py`). La suppression est
**immédiate et irréversible**, sans délai de grâce.

## Effacé

- Le compte (identifiant, adresse, mot de passe), le profil, les préférences, les sessions.
- Les projets, analyses (liens, titres, transcriptions, moments, textes), scènes, rendus,
  téléchargements, liens de partage, tâches, historique de crédits et statistiques personnelles.
- Les fichiers : vidéos, sources, miniatures, archive de données.
- La demande d'accès faite avec la même adresse, **sauf** si un autre compte utilise cette adresse.
- Les compteurs de limite de débit portant l'identifiant du compte.

Si un dossier de fichiers ne peut pas être effacé, le nettoyage du stockage réessaie. Pour les
téléchargements, il ne touche qu'aux dossiers dont l'identifiant figure dans la preuve de
suppression ; sources et rendus relèvent du nettoyage des orphelins, les archives du leur.

## Conservé

**Totaux mensuels sans identifiant** (aucun nom, adresse, lien, titre, chaîne, texte ni
transcription), ajoutés dans la même transaction que la suppression : si la copie échoue, rien
n'est effacé.

| Table | Contenu |
|---|---|
| `orphee_clipper_usage_archive` | analyses lancées, réussies, en échec, sans résultat ; minutes analysées ; moments proposés et retenus ; clips générés ; bonus consommés ; jetons et coût estimé |
| `orphee_clipper_verify_archive` | moments vérifiés, corrigés, rejetés, par version du prompt |
| `orphee_stats_archive` | `videos` et `video_seconds` (clip, compilation, classement, téléchargement), `subtitled_videos` par langue, `downloads_by_quality`, `analyses_by_platform`, `analyzed_seconds`, `credits_consumed`, `tasks_done`, `tasks_failed`, `task_seconds` par type, `transcribed_minutes`, `transcription_cost`, `translation_cost`, `translation_tokens`, `verify_tokens` |

Les mois sont ceux de l'heure de Paris, sauf `orphee_clipper_usage_archive`, qui garde les
périodes de quota. Ces totaux ne comptent que ce qui existait encore en base au moment de la
suppression.

- **Stats admin** (`/admin/clipper/stats` : usage et qualité de la vérification) : elles
  additionnent les comptes existants et ces totaux. Les statistiques par compte et le classement
  par coût ne concernent que les comptes existants.
- `orphee_stats_archive` n'est lue par **aucune route ni aucun écran** : elle se consulte en base.
  Elle ne contient que la part des comptes supprimés.
- Déjà conservés sans changement : le journal global des coûts d'IA et les compteurs globaux.
- **Preuve** (`orphee_deleted_accounts`) : ancien identifiant interne, date, `user` ou `admin`.
- Journaux des accès administrateur et des archives de données (identifiants seulement), journaux
  du serveur et sauvegardes, avec leurs durées actuelles.

**À confirmer par un juriste :** la conservation de l'ancien identifiant et des journaux ; et le
fait qu'avec très peu de comptes, un total mensuel peut ne décrire qu'une personne.

## Suppression par un administrateur : ce qui change

- `409 ACCOUNT_BUSY` si des tâches sont en cours ou en attente (une archive en préparation ne
  bloque pas). Auparavant la suppression passait quand même.
- `409 ACCOUNT_DELETION_REFUSED` pour un administrateur qui a attribué des crédits à d'autres
  comptes (auparavant : erreur 500).
- `404` pour un identifiant inconnu ou mal formé.
- L'action est journalisée (`accounts.delete`).

## Mise en service

Appliquer `athena/initdb/92_orphee_account_deletion.sql` **avant** de démarrer ce code (le
nettoyage du stockage et les stats admin lisent les nouvelles tables). Le retour arrière
(`initdb_down/92_…`) **perd les totaux conservés**. Les comptes supprimés avant cette migration ne
sont ni comptés dans les totaux ni couverts par la reprise des dossiers.

## Vérifié, et non vérifié

Vérifié sur une base PostgreSQL jetable (`tests/test_account_deletion.py`) : stats admin
identiques avant et après, totaux attendus, aucun texte personnel dans les totaux, rien d'effacé
si la copie échoue, restes effacés (adresse partagée gardée), suppression par un admin, refus,
reprise d'un dossier sans toucher à un dossier inconnu.

Non vérifié : dans Docker, avec le front, sur de vraies données, ni sur un gros compte (durée de
la transaction).
