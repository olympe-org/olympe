import os

DATABASE_URL = os.getenv("DATABASE_URL")
if not DATABASE_URL:
  raise RuntimeError("DATABASE_URL is not set. Provide it via docker-compose/.env")

# Racine du volume de stockage — SEUL app/storage/ construit des chemins
# dessous (voir orphee/docs/storage.md). STORAGE_ROOT reste la racine des
# anciens "jobs" (compilations/téléchargements simples), rangés par
# utilisateur ; tout le reste (sources, rendus, temporaires) vit sous
# STORAGE_BASE.
STORAGE_BASE = os.getenv("STORAGE_BASE", "/storage")
STORAGE_ROOT = os.getenv("STORAGE_ROOT", os.path.join(STORAGE_BASE, "jobs"))

JWT_SECRET = os.getenv("JWT_SECRET")
if not JWT_SECRET:
  raise RuntimeError("JWT_SECRET is not set. Provide it via docker-compose/.env")

JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "72"))

RESEND_API_KEY = os.getenv("RESEND_API_KEY", "")
RESEND_FROM    = os.getenv("RESEND_FROM", "notifications@vexia.studio")
# Base URL of the FRONT: deep links in emails and notifications, and the share link `{APP_URL}/v/{token}`.
APP_URL        = os.getenv("APP_URL", "https://vexia.studio")
API_URL        = os.getenv("API_URL", "https://orphee.olympe.center")

# ── Clipper IA ──────────────────────────────────────────────────────────────
# Clés optionnelles (comme RESEND_API_KEY) : le service démarre sans, chaque
# fonctionnalité clipper échoue explicitement à l'appel si sa clé manque,
# plutôt que de bloquer tout le conteneur au démarrage pour une feature
# encore derrière un feature flag.
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")

# Modèle de transcription isolé derrière services/transcribe.py — whisper-1
# est le seul modèle OpenAI à donner des timestamps par mot aujourd'hui, mais
# il est annoncé en dépréciation (26/02/2027) : ce nom doit pouvoir changer
# sans toucher au reste du pipeline.
TRANSCRIBE_MODEL = os.getenv("TRANSCRIBE_MODEL", "whisper-1")

# Pas de défaut deviné : la doc Gemini cite plusieurs noms de modèle Flash
# selon la version de page consultée. À fixer explicitement après vérification
# contre ai.google.dev/gemini-api/docs/models.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "")

# Désactivé par défaut : le nom exact du paramètre SDK pour le mode agentic
# n'a pas pu être vérifié sans accès réseau. À activer après vérification
# contre la doc google-genai live, lors du premier test réel.
GEMINI_AGENTIC_MODE = os.getenv("GEMINI_AGENTIC_MODE", "false").lower() == "true"

# Modèle léger pour l'étape verify (brief qualité, 2026-11-17) — relit chaque
# contenu détecté contre ses propres segments pour attraper un texte associé
# au mauvais timecode. Pas de défaut deviné (même logique que GEMINI_MODEL) :
# à fixer explicitement (ex. un Flash-Lite) après vérification contre la doc.
GEMINI_VERIFY_MODEL = os.getenv("GEMINI_VERIFY_MODEL", "")

# Langue des textes d'AFFICHAGE (historique, interface, mails) — distincte de
# la langue de PUBLICATION (celle des sous-titres/piste audio, résolue par
# analyse via audio_language). Pas encore exposée dans l'UI : un seul réglage
# global pour l'instant, par compte/site plus tard.
SITE_LANGUAGE = os.getenv("SITE_LANGUAGE", "fr")

# Durée max de la plage analysée en une fois (secondes).
CLIPPER_MAX_ANALYSIS_SECONDS = int(os.getenv("CLIPPER_MAX_ANALYSIS_SECONDS", "3600"))

# Analyse par tranches (brief qualité, suite, 2026-11-17) : "single" = un
# seul appel Gemini sur la vidéo entière (comportement historique) ;
# "chunked" = découpage en tranches, un appel par tranche, en parallèle.
# Passé en défaut après test réel validé (--repeat 3 chunked MEDIUM : 9-10
# contenus/run, aucun run raté, ~0,31 $/analyse) — "single" reste
# disponible pour comparer.
CLIPPER_ANALYSIS_MODE = os.getenv("CLIPPER_ANALYSIS_MODE", "chunked")

# Taille des tranches et chevauchement entre tranches voisines — 3 min de
# chevauchement par défaut = la durée max d'un "solo" (SOLO_COMPILATION_MAX_
# SECONDS), pour qu'aucun moment ne puisse être à cheval sur une frontière
# sans être entièrement visible dans au moins une tranche.
CLIPPER_CHUNK_SECONDS = float(os.getenv("CLIPPER_CHUNK_SECONDS", "600"))
CLIPPER_CHUNK_OVERLAP_SECONDS = float(os.getenv("CLIPPER_CHUNK_OVERLAP_SECONDS", "180"))

# Appels Gemini en parallèle en mode chunked — borne le débit vers l'API
# (quota/rate-limit) et la charge locale (extraction ffmpeg par tranche).
CLIPPER_CHUNK_CONCURRENCY = int(os.getenv("CLIPPER_CHUNK_CONCURRENCY", "3"))

# Valeur par défaut de `transcribe` à la création d'une source — pas encore
# passé à false par défaut (en préparation : transcription à la demande des
# seuls clips rendus, phase 4), mais configurable sans toucher au code.
CLIPPER_TRANSCRIBE_DEFAULT = os.getenv("CLIPPER_TRANSCRIBE_DEFAULT", "true").lower() == "true"

# Limite le nombre de threads ffmpeg du proxy 720p — il tourne en parallèle
# de Gemini/Whisper (diagnostic de contention CPU), ne doit pas affamer le
# reste du conteneur. 0/vide = pas de limite (laisse ffmpeg décider).
CLIPPER_PROXY_FFMPEG_THREADS = int(os.getenv("CLIPPER_PROXY_FFMPEG_THREADS", "2"))

# Rétention des fichiers : voir la section « Stockage » en fin de fichier.

# Plateformes qui passent par le proxy résidentiel (Raspberry Pi) — Twitch en
# est exclu par défaut, pas bloqué depuis l'IP du serveur.
YTDLP_PROXY_PLATFORMS = {
  p.strip() for p in os.getenv("YTDLP_PROXY_PLATFORMS", "youtube,instagram,tiktok").split(",") if p.strip()
}

# Fichier de cookies optionnel, au cas où Instagram exige une connexion.
INSTAGRAM_COOKIES_FILE = os.getenv("INSTAGRAM_COOKIES_FILE", "")

# Coût estimé par analyse (admin) — tarifs gemini-3.7-flash input/output
# distincts (le coût de sortie est nettement plus cher que l'entrée, les
# confondre sous-estime fortement le coût réel). Promo jusqu'au 31/12/2026
# d'après la doc au moment de l'implémentation, à reconfirmer sur
# ai.google.dev/gemini-api/docs/pricing si le tarif semble décaler après coup.
GEMINI_INPUT_PRICE_PER_M_PROMO     = float(os.getenv("GEMINI_INPUT_PRICE_PER_M_PROMO", "0.75"))
GEMINI_OUTPUT_PRICE_PER_M_PROMO    = float(os.getenv("GEMINI_OUTPUT_PRICE_PER_M_PROMO", "3.75"))
GEMINI_INPUT_PRICE_PER_M_STANDARD  = float(os.getenv("GEMINI_INPUT_PRICE_PER_M_STANDARD", "1.50"))
GEMINI_OUTPUT_PRICE_PER_M_STANDARD = float(os.getenv("GEMINI_OUTPUT_PRICE_PER_M_STANDARD", "7.50"))
GEMINI_PROMO_END_DATE              = os.getenv("GEMINI_PROMO_END_DATE", "2026-12-31")

WHISPER_PRICE_PER_MINUTE = float(os.getenv("WHISPER_PRICE_PER_MINUTE", "0.006"))

# Tarifs de l'étape verify — modèle distinct de GEMINI_MODEL (généralement
# moins cher), logués et affichés à part (jamais mélangés à cost_estimate,
# brief qualité point 2). Pas de défaut deviné : 0 tant que non configuré,
# plutôt qu'un tarif inventé qui fausserait silencieusement le coût affiché.
GEMINI_VERIFY_INPUT_PRICE_PER_M  = float(os.getenv("GEMINI_VERIFY_INPUT_PRICE_PER_M", "0"))
GEMINI_VERIFY_OUTPUT_PRICE_PER_M = float(os.getenv("GEMINI_VERIFY_OUTPUT_PRICE_PER_M", "0"))

# Réglage du "thinking" Gemini — MEDIUM par défaut, explicite (c'est déjà le
# défaut propre du modèle gemini-3.7-flash quand rien n'est réglé, mais
# l'écrire ici fixe le comportement indépendamment d'un futur changement de
# défaut côté Google ; surchargeable par run via scripts/clipper_test.py
# --thinking-level, voir brief variabilité). Pour Gemini 3+, thinking_level
# (LOW/MEDIUM/HIGH — MINIMAL est explicitement rejeté par l'API pour ce
# modèle) remplace thinking_budget, déprécié sur cette génération : poser les
# deux à la fois lève une erreur API (pas de priorité silencieuse côté SDK,
# vérifié contre la doc Gemini 3 au 17/11/2026). thinking_budget reste
# disponible ici seulement pour un modèle Gemini 2.5 ou antérieur.
GEMINI_THINKING_BUDGET = int(os.getenv("GEMINI_THINKING_BUDGET")) if os.getenv("GEMINI_THINKING_BUDGET") else None
GEMINI_THINKING_LEVEL  = os.getenv("GEMINI_THINKING_LEVEL", "MEDIUM") or None

# Recalage sans transcription (transcribe=false, brief point 7) : pas de mots
# pour caler précisément les bornes, on cale sur le silence ffmpeg le plus
# proche dans une fenêtre de recherche autour de la borne brute de Gemini —
# repli sur cette borne brute si aucun silence n'y est trouvé.
SILENCE_SEARCH_WINDOW_SECONDS = float(os.getenv("SILENCE_SEARCH_WINDOW_SECONDS", "1.5"))
SILENCE_NOISE_DB              = os.getenv("SILENCE_NOISE_DB", "-30dB")
SILENCE_MIN_DURATION_SECONDS  = float(os.getenv("SILENCE_MIN_DURATION_SECONDS", "0.1"))

# ── File d'attente (phase A, orphee/docs/task_queue_architecture.md) ───────
# Un seul service worker en phase A/B ("clipper" + "video" — tâche 6,
# 2026-11-18, téléchargement simple) — WORKER_QUEUES est une liste pour
# pouvoir scinder en plusieurs services dès la phase D (analyse vs rendu)
# sans changer le code, seulement la config Docker.
WORKER_QUEUES = [q.strip() for q in os.getenv("WORKER_QUEUES", "clipper,video").split(",") if q.strip()]
WORKER_CONCURRENCY = int(os.getenv("WORKER_CONCURRENCY", "2"))

# Bail nettement plus long que l'intervalle de heartbeat (brief phase A,
# point 1) : plusieurs battements manqués doivent pouvoir arriver (blip DB
# transitoire) sans qu'un worker toujours vivant perde sa tâche pour autant.
WORKER_LEASE_SECONDS = int(os.getenv("WORKER_LEASE_SECONDS", "120"))
WORKER_HEARTBEAT_SECONDS = int(os.getenv("WORKER_HEARTBEAT_SECONDS", "10"))

# Plafond dur de tâches simultanées (leased/running) par utilisateur, toutes
# files confondues — équité (brief phase A, point 4) : au-delà, les tâches
# de cet utilisateur restent `queued` même si un worker est libre, pour
# qu'un autre utilisateur ne soit jamais bloqué derrière une rafale.
WORKER_MAX_CONCURRENT_TASKS_PER_USER = int(os.getenv("WORKER_MAX_CONCURRENT_TASKS_PER_USER", "2"))

# Délai de relance après un échec transitoire : backoff exponentiel +
# jitter (RETRY_BACKOFF_BASE_SECONDS/MAX/JITTER_RATIO, brief phase B,
# tâche 2, plus loin dans ce fichier) — remplace l'ancien délai fixe.

# Intervalle du reaper (tâches dont le bail a expiré sans heartbeat — worker
# mort/gelé, brief phase A, point 1).
WORKER_REAPER_INTERVAL_SECONDS = int(os.getenv("WORKER_REAPER_INTERVAL_SECONDS", "30"))

# Délai laissé aux tâches en cours pour se terminer naturellement sur
# SIGTERM avant annulation forcée (brief phase A, point 5) — doit rester
# sous le `stop_grace_period` du service Docker, sans quoi Docker enverrait
# un SIGKILL avant que ce délai n'ait eu l'occasion de jouer.
WORKER_SHUTDOWN_GRACE_SECONDS = int(os.getenv("WORKER_SHUTDOWN_GRACE_SECONDS", "150"))

# Logs persistants (brief phase A, résistance, suite, 2026-11-18) : `docker
# logs` est perdu à chaque rebuild/recreate du conteneur (stockage propre au
# conteneur, pas au volume) — app/log_setup.py écrit en PLUS dans ce
# répertoire, sur le volume orphee-storage partagé par orphee/orphee-worker,
# qui lui survit à un rebuild. Taille bornée (fichier courant + N archives)
# pour ne jamais remplir le disque.
APP_LOG_DIR          = os.getenv("APP_LOG_DIR", os.path.join(STORAGE_BASE, "logs"))
APP_LOG_MAX_BYTES     = int(os.getenv("APP_LOG_MAX_BYTES", str(10 * 1024 * 1024)))  # 10 Mio/fichier
APP_LOG_BACKUP_COUNT = int(os.getenv("APP_LOG_BACKUP_COUNT", "5"))  # + 5 archives -> 60 Mio max/rôle

# Filet de sécurité (brief phase A, résistance, suite, 2026-11-18) : un appel
# Gemini/Whisper qui ne répond plus ne doit jamais bloquer indéfiniment —
# asyncio.to_thread() ne peut pas être interrompu de force (aucun moyen sûr
# de tuer un thread Python en cours), donc une limite explicite est le seul
# filet possible. Large : bien au-dessus d'un appel normal (observé : 50-70s
# par tranche), pour ne jamais couper un appel légitime juste lent.
GEMINI_CALL_TIMEOUT_SECONDS  = int(os.getenv("GEMINI_CALL_TIMEOUT_SECONDS", "600"))
WHISPER_CALL_TIMEOUT_SECONDS = int(os.getenv("WHISPER_CALL_TIMEOUT_SECONDS", "600"))

# Rafraîchissement SSE (brief tâche 1, 2026-11-18) : quand LISTEN/NOTIFY
# fonctionne, ce délai ne sert que de filet de sécurité (un NOTIFY manqué,
# ex. redémarrage du process entre deux notifys) — abaissé à 2s (au lieu de
# 15s) pour qu'une tâche encore "en file" (rien à notifier tant qu'aucun
# worker ne l'a prise) reste visible sans attendre inutilement. Repli plus
# lent si LISTEN est en panne, pour ne pas remettre la base sous pression.
SSE_SAFETY_TIMEOUT_SECONDS      = float(os.getenv("SSE_SAFETY_TIMEOUT_SECONDS", "2.0"))
SSE_DISCONNECTED_POLL_SECONDS   = float(os.getenv("SSE_DISCONNECTED_POLL_SECONDS", "3.0"))

# ── File d'attente, phase B (tâche 2, 2026-11-18) ───────────────────────────
#
# Créneaux de ressources globaux — limitent la concurrence RÉELLE sur une
# ressource partagée, tous workers confondus (orphee_task_resource_slots).
# "pi_download" : un seul Raspberry Pi résidentiel, 1 par défaut (augmenter
# demanderait de vérifier sa bande passante réelle en prod avant tout).
RESOURCE_SLOTS_PI_DOWNLOAD   = int(os.getenv("RESOURCE_SLOTS_PI_DOWNLOAD", "1"))
RESOURCE_SLOTS_GEMINI        = int(os.getenv("RESOURCE_SLOTS_GEMINI", "3"))
RESOURCE_SLOTS_FFMPEG_CPU    = int(os.getenv("RESOURCE_SLOTS_FFMPEG_CPU", "2"))
RESOURCE_SLOTS_TRANSCRIPTION = int(os.getenv("RESOURCE_SLOTS_TRANSCRIPTION", "2"))

# "analysis" — limite GLOBALE de concurrence sur les analyses clipper
# elles-mêmes (brief, suite tâche 2, 2026-11-18) : un créneau tenu pour
# TOUTE la durée d'une tâche clipper_analysis (pas par appel interne comme
# les autres créneaux ci-dessus) — une analyse qui n'en obtient aucun est
# remise en file sans consommer de tentative (voir clipper_task_handler.py).
RESOURCE_SLOTS_ANALYSIS = int(os.getenv("RESOURCE_SLOTS_ANALYSIS", "3"))

# "download" — même principe, pour le téléchargement simple sur la file
# (brief, tâche 6, 2026-11-18).
RESOURCE_SLOTS_DOWNLOAD = int(os.getenv("RESOURCE_SLOTS_DOWNLOAD", "3"))

# Délai de nouvelle tentative quand aucun créneau n'est libre — court,
# volontairement : ce n'est pas un échec, juste de la contention passagère,
# et ça ne consomme jamais une tentative (brief tâche 2).
RESOURCE_CONTENTION_RETRY_SECONDS = float(os.getenv("RESOURCE_CONTENTION_RETRY_SECONDS", "5.0"))

# Retries — backoff exponentiel avec jitter (brief tâche 2) : base * 2^(n-1),
# borné par un plafond, plus un jitter aléatoire (évite que toutes les
# tâches en échec au même instant ne retentent toutes exactement ensemble).
RETRY_BACKOFF_BASE_SECONDS = float(os.getenv("RETRY_BACKOFF_BASE_SECONDS", "10.0"))
RETRY_BACKOFF_MAX_SECONDS  = float(os.getenv("RETRY_BACKOFF_MAX_SECONDS", "300.0"))
RETRY_BACKOFF_JITTER_RATIO = float(os.getenv("RETRY_BACKOFF_JITTER_RATIO", "0.2"))

# Disjoncteur sur le proxy résidentiel (Pi) — brief tâche 2 : après N échecs
# CONSÉCUTIFS liés au Pi (403/429/connexion refusée/timeout SOCKS), le
# circuit s'ouvre pendant X secondes (aucune tâche Pi n'est même tentée),
# puis repasse en demi-ouvert (une seule sonde).
PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD = int(os.getenv("PI_CIRCUIT_BREAKER_FAILURE_THRESHOLD", "5"))
PI_CIRCUIT_BREAKER_OPEN_SECONDS      = float(os.getenv("PI_CIRCUIT_BREAKER_OPEN_SECONDS", "600"))
# Un seul mail d'alerte admin par ouverture — jamais un par tâche repoussée
# (brief tâche 2) : fenêtre de déduplication (ne ré-alerte pas si une
# ouverture précédente a déjà alerté il y a moins de ce délai).
PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS = float(os.getenv("PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS", "1800"))

# Argent et erreurs (brief phase B, tâche 3, 2026-11-18) — plafonds à 0 =
# désactivés (aucun plafond appliqué) : ne bloque jamais le service tant
# qu'un admin n'a pas choisi une vraie limite en dollars.
BUDGET_DAILY_CAP_USD   = float(os.getenv("BUDGET_DAILY_CAP_USD", "0"))
BUDGET_MONTHLY_CAP_USD = float(os.getenv("BUDGET_MONTHLY_CAP_USD", "0"))
BUDGET_CAP_ALERT_DEDUP_SECONDS = float(os.getenv("BUDGET_CAP_ALERT_DEDUP_SECONDS", "3600"))

# Réglages admin versionnés (brief phase B, tâche 4, 2026-11-18) — cache
# court PAR PROCESS, invalidé immédiatement à l'écriture dans le process qui
# écrit ; les autres process (ex. worker si l'écriture vient de l'api)
# convergent dans cette fenêtre plutôt que par notification inter-process.
SETTINGS_CACHE_TTL_SECONDS = float(os.getenv("SETTINGS_CACHE_TTL_SECONDS", "10"))

# ── Montage (moteur de rendu piloté par une scène JSON) ─────────────────────
# Voir orphee/docs/montage_scene_v1.md. Toutes les limites sont réglables en
# admin (orphee_admin_settings, clés "montage_*") avec repli sur ces valeurs.

def _parse_canvas_formats(raw: str) -> tuple[tuple[int, int], ...]:
  """"1080x1920,1920x1080" -> ((1080, 1920), (1920, 1080))."""
  formats = []
  for item in raw.split(","):
    item = item.strip().lower()
    if item:
      width, height = item.split("x")
      formats.append((int(width), int(height)))
  return tuple(formats)


MONTAGE_CANVAS_FORMATS = _parse_canvas_formats(os.getenv("MONTAGE_CANVAS_FORMATS", "1080x1920,1920x1080"))
MONTAGE_CANVAS_FPS = tuple(int(f) for f in os.getenv("MONTAGE_CANVAS_FPS", "30").split(",") if f.strip())

MONTAGE_MAX_CLIPS              = int(os.getenv("MONTAGE_MAX_CLIPS", "20"))
MONTAGE_MAX_TOTAL_SECONDS      = float(os.getenv("MONTAGE_MAX_TOTAL_SECONDS", "600"))
MONTAGE_MAX_GLOBAL_TEXTS       = int(os.getenv("MONTAGE_MAX_GLOBAL_TEXTS", "10"))
MONTAGE_MAX_CLIP_TEXTS         = int(os.getenv("MONTAGE_MAX_CLIP_TEXTS", "5"))
MONTAGE_MAX_TEXT_LENGTH        = int(os.getenv("MONTAGE_MAX_TEXT_LENGTH", "200"))
# Le typewriter rend une image PNG par préfixe du texte : borne dure.
MONTAGE_MAX_TYPEWRITER_CHARS   = int(os.getenv("MONTAGE_MAX_TYPEWRITER_CHARS", "60"))
# Nombre d'items visibles d'une ranked_list avant fenêtre glissante.
MONTAGE_RANKED_LIST_VISIBLE_ITEMS = int(os.getenv("MONTAGE_RANKED_LIST_VISIBLE_ITEMS", "5"))

# Répertoire des polices (registre montage/fonts.py, fontsdir des sous-titres ASS).
MONTAGE_FONTS_DIR = os.getenv("MONTAGE_FONTS_DIR", "/app/fonts")
# Aperçus (une image PNG, rendus dans le process API, priorité CPU basse) :
# nombre maximum d'aperçus calculés en même temps.
MONTAGE_PREVIEW_CONCURRENCY = int(os.getenv("MONTAGE_PREVIEW_CONCURRENCY", "1"))

# Traduction des sous-titres et des titres (services/translate.py) — modèle
# isolé, par défaut celui de l'étape verify (Flash-Lite). Tarifs à 0 tant que
# non configurés (même logique que verify : jamais de tarif inventé).
GEMINI_TRANSLATE_MODEL = os.getenv("GEMINI_TRANSLATE_MODEL", "") or GEMINI_VERIFY_MODEL
GEMINI_TRANSLATE_INPUT_PRICE_PER_M  = float(os.getenv("GEMINI_TRANSLATE_INPUT_PRICE_PER_M", "") or GEMINI_VERIFY_INPUT_PRICE_PER_M)
GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M = float(os.getenv("GEMINI_TRANSLATE_OUTPUT_PRICE_PER_M", "") or GEMINI_VERIFY_OUTPUT_PRICE_PER_M)
# Nombre de phrases envoyées par appel de traduction.
TRANSLATE_BATCH_SIZE = int(os.getenv("TRANSLATE_BATCH_SIZE", "40"))

# Préparation des sources d'un rendu : marge téléchargée autour de chaque
# extrait, et écart max entre deux extraits d'une même vidéo pour les
# télécharger en un seul segment.
MONTAGE_SEGMENT_MARGIN_SECONDS = float(os.getenv("MONTAGE_SEGMENT_MARGIN_SECONDS", "3"))
MONTAGE_SEGMENT_MERGE_GAP_SECONDS = float(os.getenv("MONTAGE_SEGMENT_MERGE_GAP_SECONDS", "30"))
# Résolution maximale des sources téléchargées pour un rendu.
MONTAGE_SOURCE_MAX_HEIGHT = int(os.getenv("MONTAGE_SOURCE_MAX_HEIGHT", "1080"))
# Rendus mis en pause par le kill switch admin `kill_switch_renders` :
# délai avant nouvelle prise (sans consommer de tentative).
MONTAGE_RENDERS_PAUSED_RETRY_SECONDS = float(os.getenv("MONTAGE_RENDERS_PAUSED_RETRY_SECONDS", "60"))


# ── Stockage : rétention, réservation d'espace, quotas ──────────────────────
# Principe : en base rien n'est jamais supprimé, les fichiers sont des caches
# qui expirent (orphee/docs/storage.md). Toutes ces valeurs sont des REPLIS :
# l'admin les règle via orphee_admin_settings (clés « storage_* », voir
# app/storage/settings.py) sans redéployer.

# Durées de rétention (heures / jours).
STORAGE_SOURCE_FILES_TTL_HOURS      = float(os.getenv("STORAGE_SOURCE_FILES_TTL_HOURS", "48"))    # proxy 720p + audio, après le dernier accès
STORAGE_FAILED_INTERMEDIATE_TTL_HOURS = float(os.getenv("STORAGE_FAILED_INTERMEDIATE_TTL_HOURS", "48"))  # intermédiaires d'un rendu en échec
STORAGE_RENDER_TTL_DAYS             = float(os.getenv("STORAGE_RENDER_TTL_DAYS", "30"))          # rendus finaux
MEDIA_URL_TTL_HOURS                 = float(os.getenv("MEDIA_URL_TTL_HOURS", "6"))               # validité d'une URL signée de lecture vidéo
STORAGE_RENDER_EXPIRY_NOTICE_DAYS   = float(os.getenv("STORAGE_RENDER_EXPIRY_NOTICE_DAYS", "3")) # mail avant expiration
STORAGE_ORPHAN_GRACE_HOURS          = float(os.getenv("STORAGE_ORPHAN_GRACE_HOURS", "24"))       # dossiers/fichiers orphelins

# Nettoyeur périodique (un seul actif à la fois, verrou consultatif).
STORAGE_CLEANER_INTERVAL_SECONDS    = float(os.getenv("STORAGE_CLEANER_INTERVAL_SECONDS", "900"))

# Réservation d'espace : marge de sécurité jamais réservée, et seuils (% du
# disque utilisé) — purge anticipée, puis blocage des nouvelles tâches.
STORAGE_SAFETY_MARGIN_GB            = float(os.getenv("STORAGE_SAFETY_MARGIN_GB", "3"))
STORAGE_PURGE_THRESHOLD_PERCENT     = float(os.getenv("STORAGE_PURGE_THRESHOLD_PERCENT", "75"))
STORAGE_BLOCK_THRESHOLD_PERCENT     = float(os.getenv("STORAGE_BLOCK_THRESHOLD_PERCENT", "85"))
STORAGE_RESERVATION_RETRY_SECONDS   = float(os.getenv("STORAGE_RESERVATION_RETRY_SECONDS", "60"))
STORAGE_ALERT_DEDUP_SECONDS         = float(os.getenv("STORAGE_ALERT_DEDUP_SECONDS", "21600"))   # une alerte admin / 6 h max

# Estimation de l'espace d'une tâche : coefficients en Mo par minute de
# vidéo, calibrés sur les tailles MESURÉES (orphee/docs/storage.md §Mesures :
# rendu 1080x1920 ≈ 46-53 Mo/min, proxy 720p ≈ 8,7, 360p ≈ 3,7, audio ≈ 0,24).
# Arrondis AU-DESSUS (marge) : on préfère réserver trop que pas assez.
STORAGE_MB_PER_MIN_RENDER           = float(os.getenv("STORAGE_MB_PER_MIN_RENDER", "55"))
STORAGE_MB_PER_MIN_PROXY_720P       = float(os.getenv("STORAGE_MB_PER_MIN_PROXY_720P", "12"))
STORAGE_MB_PER_MIN_LOWRES_360P      = float(os.getenv("STORAGE_MB_PER_MIN_LOWRES_360P", "5"))
STORAGE_MB_PER_MIN_AUDIO            = float(os.getenv("STORAGE_MB_PER_MIN_AUDIO", "0.5"))
STORAGE_MB_PER_MIN_SOURCE_1080P     = float(os.getenv("STORAGE_MB_PER_MIN_SOURCE_1080P", "30"))  # segments 1080p téléchargés par un rendu
# Les transcodages passent par des fichiers temporaires : facteur de travail.
STORAGE_WORKING_FACTOR              = float(os.getenv("STORAGE_WORKING_FACTOR", "1.5"))

# Quota d'espace par utilisateur pour ses rendus finaux (Go) — jamais
# bloquant : éviction des plus anciens. Surchargeable par utilisateur.
STORAGE_USER_QUOTA_GB               = float(os.getenv("STORAGE_USER_QUOTA_GB", "2"))
STORAGE_EVICTION_MIN_AGE_HOURS      = float(os.getenv("STORAGE_EVICTION_MIN_AGE_HOURS", "24"))   # jamais évincer un rendu plus récent
# Limite d'usage : rendus par jour et par utilisateur, 0 = illimité.
RENDER_DAILY_LIMIT                  = int(os.getenv("RENDER_DAILY_LIMIT", "0"))
# ── Pins, projects, tracking, YouTube search, credits (orphee/docs/projects.md) ──

def _env(name: str, default, cast=int):
  """An environment variable cast to `cast`; one left EMPTY in .env takes its default."""
  return cast(os.getenv(name) or default)


# Pinned videos never expire and are never evicted, but still count toward the quota.
# Maximum per user; 0 disables pinning. The admin can change it.
STORAGE_MAX_PINNED_VIDEOS = _env("STORAGE_MAX_PINNED_VIDEOS", 10)

# Projects: limits checked by the server and exposed to the front by GET /montage/config.
PROJECT_MAX_PER_USER = _env("PROJECT_MAX_PER_USER", 500)  # non-archived projects
PROJECT_MAX_SOURCES = _env("PROJECT_MAX_SOURCES", 20)  # active sources per project
PROJECT_MAX_SELECTIONS = _env("PROJECT_MAX_SELECTIONS", 100)  # active selections per project
PROJECT_MAX_SEGMENTS = _env("PROJECT_MAX_SEGMENTS", 20)  # passages per selection
PROJECT_STATE_MAX_BYTES = _env("PROJECT_STATE_MAX_BYTES", 64 * 1024)  # one step state
PROJECT_SCENE_MAX_BYTES = _env("PROJECT_SCENE_MAX_BYTES", 512 * 1024)  # one scene draft
PROJECT_TITLE_MAX_LENGTH = _env("PROJECT_TITLE_MAX_LENGTH", 100)

# Tracking: "my tasks" shows the active ones plus those finished less than N hours ago.
TRACKING_RECENT_HOURS = _env("TRACKING_RECENT_HOURS", 24, float)
TRACKING_ACTIVE_MAX_ITEMS = _env("TRACKING_ACTIVE_MAX_ITEMS", 50)
# Time-left estimate: the median duration of the latest TRACKING_ETA_SAMPLE successful tasks of the same
# kind (re-read at most every TRACKING_ETA_CACHE_SECONDS); with no history, the kind's default duration.
TRACKING_ETA_SAMPLE = _env("TRACKING_ETA_SAMPLE", 20)
TRACKING_ETA_CACHE_SECONDS = _env("TRACKING_ETA_CACHE_SECONDS", 60, float)

# YouTube search (yt-dlp ytsearch through the Pi's proxy).
YOUTUBE_SEARCH_CACHE_TTL_HOURS = _env("YOUTUBE_SEARCH_CACHE_TTL_HOURS", 24, float)  # admin setting youtube_search_cache_ttl_hours
YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR = _env("YOUTUBE_SEARCH_USER_LIMIT_PER_HOUR", 30)  # real searches per user and hour; 0 = unlimited
YOUTUBE_SEARCH_PAGE_SIZE = _env("YOUTUBE_SEARCH_PAGE_SIZE", 10)
YOUTUBE_SEARCH_MAX_RESULTS = _env("YOUTUBE_SEARCH_MAX_RESULTS", 50)  # per query, "see more" included
YOUTUBE_SEARCH_COOLDOWN_SECONDS = _env("YOUTUBE_SEARCH_COOLDOWN_SECONDS", 30, float)  # pause after a failed Pi connection
YOUTUBE_SEARCH_TIMEOUT_SECONDS = _env("YOUTUBE_SEARCH_TIMEOUT_SECONDS", 30, float)  # longest a yt-dlp call may take

# Credits: what the front shows as the cost of an AI analysis (consumption is 1 per successful analysis, see clipper_store).
CLIPPER_ANALYSIS_CREDIT_COST = _env("CLIPPER_ANALYSIS_CREDIT_COST", 1)
