SUBTITLES_FAILED = "SUBTITLES_FAILED"
SUBTITLES_FAILED_ACTION = "Relance le rendu sans sous-titres, ou contacte le support si le problème persiste."


class ClipperError(Exception):
  """Erreur métier du clipper — toujours traduite en { code, message, action? }.

  code : un des codes fixes du brief (SOURCE_PRIVATE, SOURCE_UNSUPPORTED,
  PLATFORM_BLOCKED, RANGE_REQUIRED, VIDEO_TOO_LONG, QUOTA_EXCEEDED,
  AI_UNAVAILABLE, RENDER_FAILED, RANGE_UNSUPPORTED_PLATFORM, INTERNAL,
  SOURCE_FILE_CORRUPT — brief phase A, résistance, 2026-11-18 : un fichier
  vidéo/audio produit par le pipeline s'avère tronqué/illisible à l'usage
  — jamais confondu avec INTERNAL, qui ne dit rien d'actionnable ;
  PROVIDER_BILLING_EXHAUSTED, BUDGET_CAP_REACHED — brief phase B, tâche 3,
  2026-11-18, voir orphee/docs/error_catalogue.md pour la table complète).
  """

  def __init__(self, code: str, message: str, action: str | None = None, is_payment_exhausted: bool = False):
    super().__init__(message)
    self.code = code
    self.message = message
    self.action = action
    # Distingue un solde prépayé épuisé (402) d'un simple rate-limit (429) :
    # seul le premier déclenche l'alerte admin unique (voir brief, point 10).
    self.is_payment_exhausted = is_payment_exhausted

  def to_dict(self) -> dict:
    out = {"code": self.code, "message": self.message}
    if self.action:
      out["action"] = self.action
    return out


# Sous-chaînes connues (yt-dlp / ffmpeg / Gemini / OpenAI) -> code clipper.
# Vérifiées sur la sortie brute en minuscules ; la sortie d'origine reste dans
# les logs serveur et dans `error` en base pour l'admin.
_KNOWN_PATTERNS: list[tuple[str, str, str]] = [
  ("private video",               "SOURCE_PRIVATE",     "Cette vidéo est privée."),
  ("this video is private",       "SOURCE_PRIVATE",     "Cette vidéo est privée."),
  ("video unavailable",           "SOURCE_UNSUPPORTED", "Cette vidéo n'est plus disponible."),
  ("unsupported url",             "SOURCE_UNSUPPORTED", "Ce lien n'est pas pris en charge."),
  ("no video formats",            "SOURCE_UNSUPPORTED", "Impossible de lire cette vidéo."),
  ("sign in to confirm",          "PLATFORM_BLOCKED",   "La plateforme bloque l'accès pour le moment."),
  ("http error 403",              "PLATFORM_BLOCKED",   "La plateforme a refusé le téléchargement (403)."),
  ("http error 429",              "PLATFORM_BLOCKED",   "Trop de requêtes vers la plateforme, réessaie plus tard."),
  ("rate limit",                  "AI_UNAVAILABLE",     "Service IA temporairement surchargé, réessaie plus tard."),
  # Défense en profondeur (brief phase A, résistance) : un "moov atom not
  # found" ffmpeg peut aussi surgir d'un chemin qui n'appelle pas
  # ffmpeg.ensure_valid_media directement (ex. _run elle-même échouant sur
  # un fichier d'ENTRÉE corrompu) — ne jamais le laisser retomber sur
  # INTERNAL, qui ne dit rien d'actionnable.
  ("moov atom not found",         "SOURCE_FILE_CORRUPT", "Fichier vidéo corrompu ou incomplet."),
  ("invalide ou incomplet",       "SOURCE_FILE_CORRUPT", "Fichier vidéo/audio corrompu ou incomplet."),
]

# error_kind (brief phase A, point 1 — reprise du file de tâches) : un code
# métier clipper se traduit toujours en 'transient' (nouvelle tentative
# plausible) ou 'permanent' (la même requête échouera à nouveau tant que
# l'utilisateur ne change rien) — jamais ambigu, pour que la supervision
# (orphee_tasks.error_kind) reflète fidèlement si réessayer a un sens.
_PERMANENT_CODES = {
  "SOURCE_PRIVATE", "SOURCE_UNSUPPORTED", "RANGE_REQUIRED", "VIDEO_TOO_LONG",
  "RANGE_UNSUPPORTED_PLATFORM", "QUOTA_EXCEEDED",
  # Brief phase B, tâche 3, 2026-11-18 : retenter la MÊME tâche tout de
  # suite n'a aucun sens tant que le disjoncteur de facturation ou le
  # plafond budgétaire reste actif — une vraie nouvelle tentative n'a de
  # sens qu'après une action admin (réarmement) ou le prochain jour/mois.
  "PROVIDER_BILLING_EXHAUSTED", "BUDGET_CAP_REACHED",
  # Montage : la préparation des sous-titres a échoué sur une erreur de code ou
  # de donnée (pas un service IA indisponible, qui garde AI_UNAVAILABLE) :
  # réessayer à l'identique échouerait pareil — et un retry ne doit pas repayer.
  "SUBTITLES_FAILED",
}


def error_kind_for_code(code: str) -> str:
  """'permanent' si réessayer la MÊME requête ne peut pas aboutir sans
  action de l'utilisateur, 'transient' sinon (réseau, service IA
  surchargé, fichier corrompu — un nouveau téléchargement/encodage a de
  vraies chances de réussir)."""
  return "permanent" if code in _PERMANENT_CODES else "transient"


def map_download_error(raw: str) -> ClipperError:
  low = raw.lower()
  for pattern, code, message in _KNOWN_PATTERNS:
    if pattern in low:
      return ClipperError(code, message)
  return ClipperError("INTERNAL", "Le téléchargement a échoué. Réessaie, ou contacte le support si ça persiste.")


def map_ai_error(raw: str, provider: str) -> ClipperError:
  low = raw.lower()
  if "402" in low or "insufficient" in low:
    # Brief phase B, tâche 3, 2026-11-18 : code dédié (pas AI_UNAVAILABLE,
    # qui laisserait croire à un simple blip réessayable) — déclenche le
    # disjoncteur de facturation (voir clipper_pipeline._handle_billing_exhausted)
    # qui bloque toute NOUVELLE analyse jusqu'à réarmement admin explicite.
    return ClipperError(
      "PROVIDER_BILLING_EXHAUSTED",
      f"Solde {provider} épuisé : le service d'analyse IA est suspendu en attente d'un réarmement par l'équipe.",
      action="Réessaie plus tard.",
      is_payment_exhausted=True,
    )
  if "429" in low or "rate limit" in low:
    return ClipperError("AI_UNAVAILABLE", f"{provider} est surchargé, réessaie plus tard.")
  for pattern, code, message in _KNOWN_PATTERNS:
    if pattern in low:
      return ClipperError(code, message)
  return ClipperError("AI_UNAVAILABLE", f"Erreur {provider} inattendue. Réessaie plus tard.")
