# File d'attente multi-utilisateur Orphée — plan d'architecture

> **Document d'origine, non tenu à jour.** C'est le plan écrit **avant** de coder la file. Elle existe désormais :
> [`app/task_queue/`](../app/task_queue/) et [`app/worker.py`](../app/worker.py). En cas d'écart, le code fait foi ; les
> noms de fichiers et les étapes décrits plus bas sont ceux de l'époque.

Statut à la rédaction : plan, aucune implémentation.

Portée : remplacer `BackgroundTasks.add_task` (clipper + ancien rendu + téléchargeur) par une
file d'attente PostgreSQL partagée, avec limiteurs de ressources globaux, équité par
utilisateur, et un service worker séparé — prérequis à la phase 4 (rendu des clips détectés
par le clipper), qui doit être construite au-dessus de cette file, pas à côté.

---

## 1. Décision bibliothèque : Procrastinate vs maison

**Recommandation : implémentation maison**, sur `psycopg3` + `FOR UPDATE SKIP LOCKED`, pas
Procrastinate. Vérifié contre la doc officielle et le code source (pas seulement la mémoire du modèle) :
[howto/advanced/shutdown.md](https://github.com/procrastinate-org/procrastinate/blob/main/docs/howto/advanced/shutdown.md),
[howto/production/retry_stalled_jobs.md](https://github.com/procrastinate-org/procrastinate/blob/main/docs/howto/production/retry_stalled_jobs.md),
[issue #1633](https://github.com/procrastinate-org/procrastinate/issues/1633),
[DeepWiki — Workers and Job Processing](https://deepwiki.com/procrastinate-org/procrastinate/2.2-workers-and-job-processing).

Ce que Procrastinate fait bien : actif (3.11.0, nov. 2026), Python 3.10+/PostgreSQL 13+,
`PsycopgConnector`/`SyncPsycopgConnector` (psycopg3 natif), retries via `RetryStrategy`,
verrou de dédup via `queueing_lock`, arrêt propre sur SIGINT/SIGTERM.

Pourquoi on ne le prend pas, malgré ça :

1. **Schéma et migrations propres à la lib.** Procrastinate gère ses propres tables et son
   propre outil de migration — ça crée un second système de migration à côté de la convention
   du projet (`athena/initdb/NN_*.sql`, un fichier numéroté par changement). Le point 14 du
   brief interdit explicitement les systèmes parallèles "au cas où".
2. **Pas de cap de concurrence global confirmé.** Le seul réglage trouvé est `concurrency` au
   niveau d'UN worker (combien de jobs ce process traite en même temps via asyncio) — pas un
   plafond partagé entre plusieurs process/containers. Le point 4 du brief (limiter Gemini/Pi/
   ffmpeg globalement, tous workers confondus) est justement le point le plus dur à satisfaire,
   et Procrastinate ne le résout pas : il faudrait construire la même table de jetons
   PostgreSQL par-dessus, de toute façon.
3. **Heartbeat/stalled jobs semi-manuel, et un bug ouvert.** La récupération des jobs bloqués
   passe par une tâche périodique qu'on programme soi-même (`get_stalled_jobs()` + un
   `queueing_lock="retry_stalled_jobs"`), pas un mécanisme automatique. Et l'
   [issue #1633](https://github.com/procrastinate-org/procrastinate/issues/1633) documente un
   faux positif : le heartbeat d'un worker encore vivant peut s'arrêter pendant un arrêt
   propre, faisant croire à un autre worker qu'il peut reprendre un job toujours en cours.
   Une colonne `leased_until` + heartbeat maison n'est pas moins fiable.
4. **Volume de tâches modeste.** On a une poignée de types de tâches (analyse clipper, rendu,
   téléchargement) — un module maison de 400-500 lignes, sur les mêmes patterns psycopg3/
   FastAPI déjà en place, reste entièrement typé, testable et audité dans notre code (point 14),
   sans dépendance ni CLI ni surface de config supplémentaire à apprendre.

Ce n'est pas un rejet définitif : si le nombre de types de tâches explose plus tard (cron,
écosystème de plugins), le sujet peut être rouvert. Pour l'instant, le gain ne couvre pas le
point le plus dur (limiteurs globaux) et coûte un système de migration en plus.

---

## 2. Granularité : on ne touche pas aux étapes existantes

**Une tâche de la file = un "job" tel qu'il existe déjà aujourd'hui** (une analyse clipper,
une relance, un rendu multi-clips, un téléchargement brut) — **pas** une tâche par étape
interne. Le suivi fin par étape (`ALL_STEPS`, les colonnes de statut sur
`orphee_clipper_sources`, `_steps_to_run`) reste intact dans `clipper_store.py` /
`clipper_pipeline.py`. La file répond à "quel worker prend cette tâche, avec quel budget de
ressources, que se passe-t-il si le worker meurt" — pas "dans quel état est le pipeline",
question déjà bien répondue par le code existant.

C'est ce qui permet de satisfaire le point 14 (zéro duplication) : la file absorbe
l'ordonnancement, jamais la logique métier.

---

## 3. Tables

### 3.1 `orphee_tasks` — table générique de file d'attente

```sql
CREATE TABLE orphee_tasks (
  id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
  task_type          TEXT NOT NULL,                 -- 'clipper_analysis' | 'video_render' | 'video_download' | ...
  queue_name         TEXT NOT NULL,                  -- route vers quel(s) worker(s) ; ex. 'clipper', 'render'
  user_id            UUID NOT NULL REFERENCES orphee_users(id) ON DELETE CASCADE,
  payload            JSONB NOT NULL,                 -- validé par un modèle Pydantic par task_type, jamais un dict libre côté appelant
  status             TEXT NOT NULL DEFAULT 'queued'
                        CHECK (status IN ('queued','leased','running','done','failed','cancelled')),
  priority           SMALLINT NOT NULL DEFAULT 0,    -- réservé, non exploité avant la phase E (abonnements)
  credit_type        TEXT NOT NULL DEFAULT 'ai_analysis', -- réservé ; seule valeur active aujourd'hui
  attempt            INTEGER NOT NULL DEFAULT 0,
  max_attempts       INTEGER NOT NULL DEFAULT 3,
  run_at             TIMESTAMPTZ NOT NULL DEFAULT now(), -- permet un backoff de relance différé
  locked_by          TEXT,                            -- identifiant du worker (hostname:pid)
  leased_until       TIMESTAMPTZ,
  last_heartbeat_at  TIMESTAMPTZ,
  cancel_requested   BOOLEAN NOT NULL DEFAULT false,
  progress           JSONB,                           -- {"step": "...", "pct": 0-100} — pour l'affichage SSE
  error              TEXT,
  error_kind         TEXT CHECK (error_kind IN ('transient','permanent')),
  result             JSONB,
  related_entity_type TEXT,                           -- 'clipper_source' | 'orphee_job' — la table métier reste la source de vérité
  related_entity_id  UUID,
  created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
  started_at         TIMESTAMPTZ,
  finished_at        TIMESTAMPTZ
);

CREATE INDEX idx_orphee_tasks_dequeue ON orphee_tasks (queue_name, priority DESC, run_at)
  WHERE status = 'queued';
CREATE INDEX idx_orphee_tasks_user_id ON orphee_tasks (user_id);
CREATE INDEX idx_orphee_tasks_lease ON orphee_tasks (leased_until)
  WHERE status IN ('leased','running');
```

L'index `idx_orphee_tasks_dequeue` est partiel (`WHERE status='queued'`) : il ne grossit jamais
avec l'historique des tâches terminées, et la requête de dequeue ne scanne jamais que les
tâches encore en attente — pas de N+1, pas de scan complet.

### 3.2 `orphee_task_resource_slots` — jetons de concurrence globale

```sql
CREATE TABLE orphee_task_resource_slots (
  resource_name    TEXT NOT NULL,         -- 'gemini' | 'pi_download' | 'ffmpeg_encode'
  slot_index        INTEGER NOT NULL,
  held_by_task_id   UUID REFERENCES orphee_tasks(id) ON DELETE SET NULL,
  acquired_at       TIMESTAMPTZ,
  PRIMARY KEY (resource_name, slot_index)
);
```

La capacité d'une ressource = son nombre de lignes. Au démarrage, le worker s'assure qu'il
existe exactement N lignes par ressource (N lu depuis la config, ex.
`GEMINI_CONCURRENCY_LIMIT`), en ajoutant/retirant des lignes — pas une migration par
changement de capacité.

Acquisition (même mécanique `SKIP LOCKED` que le dequeue de tâches, donc un seul motif à
maintenir) :

```sql
UPDATE orphee_task_resource_slots
SET held_by_task_id = %(task_id)s, acquired_at = now()
WHERE (resource_name, slot_index) IN (
  SELECT resource_name, slot_index FROM orphee_task_resource_slots
  WHERE resource_name = %(resource)s AND held_by_task_id IS NULL
  ORDER BY slot_index LIMIT 1
  FOR UPDATE SKIP LOCKED
)
RETURNING slot_index;
```

Libération : `held_by_task_id = NULL, acquired_at = NULL WHERE held_by_task_id = %(task_id)s`.

Ça donne directement l'acquisition **par phase** demandée au point 4 : une tâche de rendu
acquiert un jeton `pi_download` seulement pendant le téléchargement, le relâche, puis acquiert
un jeton `ffmpeg_encode` seulement pendant l'encodage.

Pas de table d'événements séparée : la colonne `progress` sur `orphee_tasks` suffit à l'usage
SSE actuel (afficher l'étape en cours), sans introduire un historique que personne n'a demandé
(point 14 — pas d'abstraction prématurée).

### 3.3 Crédits — une colonne ajoutée, pas une refonte

`orphee_clipper_usage` et `orphee_clipper_credit_adjustments` (migration 56, déjà en place)
gardent leur forme actuelle. On ajoute seulement :

```sql
ALTER TABLE orphee_clipper_usage ADD COLUMN credit_type TEXT NOT NULL DEFAULT 'ai_analysis';
ALTER TABLE orphee_clipper_credit_adjustments ADD COLUMN credit_type TEXT NOT NULL DEFAULT 'ai_analysis';
```

Réservée, une seule valeur active pour l'instant — le modèle par période existant répond déjà
au besoin, aucune raison de le redessiner.

---

## 4. Cycle de vie d'une tâche

1. **Enqueue** — le routeur (`clipper.py`, `video.py`) insère une ligne `status='queued'` au
   lieu d'appeler `background_tasks.add_task(...)`. Le payload est construit depuis le modèle
   Pydantic de la requête, inchangé par ailleurs.
2. **Dequeue (lease)** — un worker boucle sur une requête `SKIP LOCKED` :

   ```sql
   WITH candidate AS (
     SELECT id FROM orphee_tasks
     WHERE status = 'queued' AND queue_name = %(queue)s AND run_at <= now()
     ORDER BY priority DESC, created_at
     FOR UPDATE SKIP LOCKED
     LIMIT 1
   )
   UPDATE orphee_tasks t SET
     status = 'leased', locked_by = %(worker_id)s,
     leased_until = now() + interval '%(lease_seconds)s seconds',
     last_heartbeat_at = now(),
     started_at = coalesce(t.started_at, now()),
     attempt = t.attempt + 1
   FROM candidate WHERE t.id = candidate.id
   RETURNING t.*;
   ```

   Équité par utilisateur : la CTE `candidate` est étendue en phase A par un filtre/tri qui
   favorise l'utilisateur ayant le moins de tâches `leased`/`running` en ce moment (round-robin),
   plus un plafond configurable de tâches simultanées et de profondeur de file par utilisateur
   (lu depuis `orphee_users` ou la config) — le détail exact de cette requête est affiné à
   l'implémentation, pas figé ici pour éviter de sur-spécifier avant d'avoir le vrai jeu de
   données de charge.
3. **Running** — le worker appelle la fonction métier **existante** (`run_analysis`,
   `render_video`, `yt_dlp.download`), passe `status='running'`, et maintient un battement de
   coeur (`last_heartbeat_at`, `leased_until` prolongé) toutes les ~10s pendant toute la durée
   de la tâche, via une tâche asyncio parallèle à la tâche elle-même.
4. **Terminaison** :
   - succès → `status='done'`, `finished_at=now()`, `result` rempli.
   - échec → le handler classe l'erreur en `error_kind` (`transient` : réseau, 5xx, timeout —
     `permanent` : validation, entrée invalide). Transitoire et `attempt < max_attempts` →
     retour à `status='queued'` avec `run_at = now() + backoff(attempt)` ; sinon `status='failed'`.
   - annulation → `cancel_requested=true` posé par l'API (peut être un process différent du
     worker qui exécute la tâche) ; le handler le vérifie aux points de contrôle déjà existants
     (équivalent de l'actuel `was_cancelled()`, mais lu en base plutôt que dans un set mémoire,
     puisque l'annulation peut venir d'un autre process que celui qui tient la tâche) et tue son
     propre sous-process (yt-dlp/ffmpeg) comme aujourd'hui.
5. **Worker mort** — un "reaper" (tâche périodique, élue via `pg_try_advisory_lock` pour éviter
   que plusieurs workers la lancent en double) trouve les tâches `leased`/`running` dont
   `leased_until < now()`, les repasse en `queued` (ou `failed` si `attempt >= max_attempts`),
   et libère les jetons `orphee_task_resource_slots` qu'elles tenaient — ça remplace le
   `db_recover_interrupted_jobs()` actuel (qui ne fait que marquer en échec au démarrage, sans
   vraie reprise) par une détection continue, pas seulement au boot.

---

## 5. Services Docker

Nouveau service `orphee-worker` dans `docker-compose.yml` : même image que `orphee` (même
Dockerfile, même code), commande différente (`python -m app.worker` au lieu d'uvicorn), avec :

```yaml
orphee-worker:
  build: ./orphee
  command: python -m app.worker
  environment:
    WORKER_QUEUES: "clipper,render,download"
    WORKER_CONCURRENCY: "4"
  deploy:
    resources:
      limits:
        cpus: "2.0"
  depends_on: [athena]
```

Le container `orphee` (API) continue de servir HTTP/SSE et ne fait plus qu'**enqueuer** —
il ne lance plus aucune pipeline lui-même via `BackgroundTasks`. Le nombre de workers et leurs
limites CPU sont scalables indépendamment (`docker compose up -d --scale orphee-worker=3`, ou
des services nommés distincts type `orphee-worker-render` / `orphee-worker-analysis` si des
profils CPU différents sont utiles plus tard).

---

## 6. Interaction avec `job_store` / `clipper_store` / le pipeline actuel

- **`clipper_store.py`** : aucun changement de schéma ni de logique. Seul change l'appelant :
  `clipper.py` (création de source, `/retry`) insère une ligne `orphee_tasks` au lieu
  d'appeler `background_tasks.add_task(run_analysis, ...)`. Le handler du worker pour
  `task_type='clipper_analysis'` déballe le payload et appelle `run_analysis`/`prepare_retry`
  tels qu'ils existent aujourd'hui.
- **`job_store.py`** : son rôle se scinde en deux, qui étaient confondus jusqu'ici dans le
  dict mémoire `_jobs` :
  - le registre de sous-process (`_processes`, `register_process`/`unregister_process`) reste
    utile mais devient **local au worker qui exécute la tâche** — il n'a jamais eu besoin
    d'être partagé entre process, seulement entre la tâche de fond et sa propre annulation.
  - le statut "où en est ce job" cesse de vivre uniquement dans `_jobs` (qui suppose API et
    pipeline dans le même process) : la vérité devient `orphee_tasks.status` + la ligne
    métier `orphee_jobs` (titre, taille, durée, erreur — inchangée). `_jobs` est soit
    supprimé, soit réduit à un cache local de courte durée côté worker.
- **SSE** (`clipper.py`, `video.py`) : aujourd'hui, le générateur relit un dict mémoire du
  même process toutes les 0.5s. Une fois le worker dans un process séparé, ce n'est plus
  possible — d'où `LISTEN/NOTIFY` (point 11 du brief), nécessaire dès que le travail quitte le
  process API, donc dès la phase A, pas différé. Le worker fait `NOTIFY orphee_tasks_channel`
  à chaque changement de statut/progress ; l'API `LISTEN`-ne ce canal et, à chaque notification
  concernant une tâche qu'un flux SSE ouvert surveille, relit `orphee_clipper_sources`/
  `orphee_jobs` et renvoie exactement la même vue qu'aujourd'hui (`_source_view`, `_job_view`)
  — ce code de mise en forme ne change pas, seul le déclencheur change (notification au lieu
  de poll). Position dans la file et ETA affichés en SSE se calculent depuis
  `orphee_tasks` (rang parmi les `queued` du même `queue_name`, estimation depuis la durée
  moyenne des tâches terminées récemment).

---

## 7. Migrations (numérotation `athena/initdb`, une par changement)

| Fichier | Contenu |
|---|---|
| `64_orphee_tasks.sql` | table `orphee_tasks` + index |
| `65_orphee_task_resource_slots.sql` | table des jetons de concurrence |
| `66_orphee_clipper_usage_credit_type.sql` | colonne `credit_type` réservée sur `orphee_clipper_usage` et `orphee_clipper_credit_adjustments` |

Pas de migration pour `orphee_jobs` ni `orphee_clipper_sources` : ces tables ne changent pas de
forme, seulement de mécanisme d'ordonnancement en amont.

---

## 8. Refactor vs. laissé en l'état

**Refactoré** (et pourquoi) :

- `video.py` (routeur) — remplace `background_tasks.add_task(...)` par `enqueue_task(...)`
  pour `/render` et `/download`. C'est exactement la migration demandée au point 8/phase D :
  unifier dans une seule file.
- `job_store.py` — scission décrite en §6 : le registre de sous-process reste, le dict `_jobs`
  comme *unique* source de vérité du statut disparaît. Raison : c'est précisément l'hypothèse
  "même process" qui casse dès qu'un worker tourne dans un container séparé — la garder serait
  recréer une deuxième source de vérité en silence (interdit par le point 14).
- `clipper.py` / `clipper_pipeline.py` — seuls les points d'entrée externes changent (appel
  d'ordonnancement, générateur SSE). `_steps_to_run`, le chunking, le verify : inchangés.
- `gemini_clipper.py`, `gemini_verify.py`, `yt_dlp.py` (téléchargement proxy Pi) — l'appel
  réseau effectif est entouré d'une acquisition/libération de jeton (`async with
  resource_slot("gemini"): ...`). Raison : ce sont exactement les trois ressources nommées au
  point 4, et il faut un point de passage unique par ressource pour que le plafond soit réel.

**Laissé en l'état** (et pourquoi) :

- `clipper_store.py` et toutes ses colonnes de suivi par étape — déjà à la bonne granularité
  pour la reprise ; ajouter une file ne change pas ce qu'est une étape, seulement qui en
  déclenche l'exécution.
- `ffmpeg.py`, `clipper_chunking.py`, `recalibrate.py`, `transcribe.py`, les prompts — logique
  métier pure, aucun lien avec l'ordonnancement.
- Forme de la table `orphee_jobs` — reste la trace durable du résultat métier d'un rendu/
  téléchargement (titre, taille, durée, erreur) ; seul change ce qui pilote son cycle de vie.
- `orphee_clipper_usage` / `orphee_clipper_credit_adjustments` — le modèle par période (brief
  56) répond déjà au besoin ; on ajoute une colonne, on ne redessine rien.
- Service email, endpoints de stats admin — lisent un résultat déjà posé en base, indifférents
  à la façon dont il a été ordonnancé.

---

## 9. Découpage en phases

| Phase | Contenu |
|---|---|
| **A** | `orphee_tasks` + service `orphee-worker` + migration des **analyses clipper** sur la file (enqueue depuis `clipper.py`, lease/heartbeat/reaper, équité par utilisateur + plafonds configurables, SSE via LISTEN/NOTIFY, vue admin basique de la file) |
| **B** | `orphee_task_resource_slots` (Gemini/Pi/ffmpeg), retries classés transitoire/permanent avec backoff, circuit breaker sur le proxy Pi + email d'alerte admin |
| **C** | 1080p à la demande via `get_content_media`, Whisper uniquement sur les clips vérifiés en fin d'analyse |
| **D** | migration du rendu et du téléchargeur (`video.py`) sur la même file ; suppression du chemin `BackgroundTasks` devenu mort ; `job_store._jobs` réduit à un cache local worker |
| **E** | priorités d'abonnement (`orphee_tasks.priority` alimentée), `credit_type` différencié au-delà de `ai_analysis`, affinage position-file/ETA en SSE |

Un court README du système de file (`orphee/docs/task_queue_architecture.md`, ce document)
est tenu à jour à la fin de chaque phase plutôt que de créer un second document séparé.

---

## 10. Phase A — implémenté (2026-11-18)

Ajustements validés avant le "go" et comment ils sont couverts :

1. **Double exécution** — `task_queue.LeaseHeartbeat` tourne dans un **thread dédié** (jamais
   sur la boucle asyncio de la tâche), connexion psycopg **synchrone** à chaque battement.
   Bail 120s / heartbeat 10s (configurables). Fencing : chaque écriture (`complete_task`,
   `fail_task`, `release_task`, heartbeat) filtre sur `locked_by + lease_token` — 0 ligne
   affectée = la tâche n'est plus possédée, aucune écriture métier n'est tentée derrière
   (`orphee/app/worker.py:_execute_task`). Testé réellement (pas en mock) dans
   `test_task_queue.py::test_stale_worker_cannot_complete_after_another_worker_reclaimed`.
2. **force=true une seule fois** — colonne `orphee_tasks.forced_steps_done`, posée par
   `clipper_pipeline.run_analysis` juste après l'exécution forcée (jamais avant), lue par
   `clipper_task_handler.handle_clipper_analysis` pour retirer l'étape déjà forcée de
   `only_steps` avant toute nouvelle tentative de la MÊME tâche. Testé dans
   `test_clipper_task_handler.py` et `test_task_queue.py::test_mark_forced_step_done_is_idempotent`.
3. **Workers** — un seul service (`orphee-worker`, `WORKER_QUEUES=clipper`) ; `WORKER_QUEUES`
   est déjà une liste et le worker boucle sur chaque file listée, prêt pour une scission en
   `orphee-worker-render` à la phase D sans toucher au code.
4. **Équité par utilisateur** — plafond dur configurable (`WORKER_MAX_CONCURRENT_TASKS_PER_USER`,
   défaut 2) ET tri par nombre de tâches en cours (round-robin) dans `claim_next_task`. Testé
   réellement avec deux comptes (`test_fairness_prefers_user_with_fewer_running_tasks`,
   `test_max_concurrent_per_user_cap_blocks_further_claims`).
5. **Arrêt propre** — `docker-compose.yml` : `stop_grace_period: 180s` sur `orphee-worker`,
   au-dessus de `WORKER_SHUTDOWN_GRACE_SECONDS` (150s). Sur SIGTERM, le worker arrête de
   réclamer de nouvelles tâches ; une tâche en cours a jusqu'à ce délai pour se terminer, puis
   est annulée et son bail relâché (`release_task`, retour en `queued`, reprise par étape).
6. **LISTEN/NOTIFY** — trigger SQL (`orphee_tasks_notify`, migration 64) qui NOTIFY
   uniquement sur changement de `status`/`progress`/`result` (jamais le heartbeat seul),
   payload = id de tâche. `app/task_events.py` : connexion LISTEN persistante côté API,
   reconnexion avec backoff, repli sur un polling **lent** (3s) tant qu'elle est en panne,
   contre un polling rapide (15s de filet de sécurité) quand elle fonctionne.
7. *(reporté à la phase B, pas d'objet en phase A — pas encore de jetons de ressource.)*
8. **Crédit jamais consommé deux fois** — colonne `orphee_clipper_sources.credit_consumed_at`
   (migration 65), posée atomiquement au tout début de `db_record_success` : une deuxième
   exécution de la même source (reprise après mort de worker, échec transitoire relancé)
   trouve la colonne déjà posée et s'arrête avant toute écriture de quota/bonus. Testé dans
   `test_credit_idempotency.py`.

**Changements** : migrations `64_orphee_tasks.sql` (table + trigger NOTIFY), `65_orphee_clipper_sources_credit_idempotency.sql` ;
nouveaux modules `app/task_queue.py`, `app/task_events.py`, `app/worker.py`,
`app/clipper_task_handler.py` ; `clipper.py` n'appelle plus `run_analysis` via
`BackgroundTasks` mais `task_queue.enqueue_task(...)`, et son flux SSE lit désormais
`db_get_source_json_safe`/le bus d'événements au lieu du cache mémoire (devenu local au
worker, plus jamais tenu à jour côté API) ; `clipper_pipeline.run_analysis` gagne un
paramètre `task_id` optionnel (seul usage : `mark_forced_step_done`) ; `docker-compose.yml`
gagne le service `orphee-worker` (même image, `ROLE=worker` via `entrypoint.sh`).
139 tests passants (dont 16 d'intégration PostgreSQL réelle pour `task_queue.py`).

**Pas encore fait** (prochaine étape avant un `docker compose build && up` réel) : build +
démarrage du service `orphee-worker`, puis un test réel bout-en-bout (création d'une source,
vérification que le worker la traite, SSE qui suit sans le ancien poll à 0.5s).
