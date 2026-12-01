import re

SUBTITLES_FAILED = "SUBTITLES_FAILED"
SUBTITLES_FAILED_ACTION = "Relance le rendu sans sous-titres, ou contacte le support si le problème persiste."


class ClipperError(Exception):
  """Business error of the clipper, always returned as {code, message, action?}.

  `code` is one of a fixed set; the full table is in docs/error_catalogue.md."""

  def __init__(self, code: str, message: str, action: str | None = None, is_payment_exhausted: bool = False,
               provider: str | None = None):
    super().__init__(message)
    self.code = code
    self.message = message
    self.action = action
    # Tells exhausted credit (402) apart from a plain rate limit (429): only the former opens the
    # billing breaker and alerts the admins.
    self.is_payment_exhausted = is_payment_exhausted
    self.provider = provider    # which AI service refused, for the admins' alert

  def to_dict(self) -> dict:
    out = {"code": self.code, "message": self.message}
    if self.action:
      out["action"] = self.action
    return out


# Known substrings of yt-dlp, ffmpeg, Gemini and OpenAI errors -> clipper code, matched on the
# lowercased raw output. The original stays in the server logs and in the `error` column.
_INSTAGRAM_EMPTY = "Instagram n'a pas renvoyé la vidéo. Réessaie dans quelques instants."
_KNOWN_PATTERNS: list[tuple[str, str, str]] = [
  # First: yt-dlp's long message also talks about signing in.
  ("empty media response",        "PLATFORM_BLOCKED",   _INSTAGRAM_EMPTY),
  ("private video",               "SOURCE_PRIVATE",     "Cette vidéo est privée."),
  ("this video is private",       "SOURCE_PRIVATE",     "Cette vidéo est privée."),
  ("video unavailable",           "SOURCE_UNAVAILABLE", "Cette vidéo n'est plus disponible."),
  ("video is unavailable",        "SOURCE_UNAVAILABLE", "Cette vidéo n'est plus disponible."),
  ("video is not available",      "SOURCE_UNAVAILABLE", "Cette vidéo n'est pas disponible."),
  ("video has been removed",      "SOURCE_UNAVAILABLE", "Cette vidéo a été supprimée."),
  ("unsupported url",             "SOURCE_UNSUPPORTED", "Ce lien n'est pas pris en charge."),
  ("no video formats",            "SOURCE_UNSUPPORTED", "Impossible de lire cette vidéo."),
  ("sign in to confirm",          "PLATFORM_BLOCKED",   "La plateforme bloque l'accès pour le moment."),
  ("http error 403",              "PLATFORM_BLOCKED",   "La plateforme a refusé le téléchargement (403)."),
  ("http error 429",              "PLATFORM_BLOCKED",   "Trop de requêtes vers la plateforme, réessaie plus tard."),
  ("rate limit",                  "AI_UNAVAILABLE",     "Service IA temporairement surchargé, réessaie plus tard."),
  # "moov atom not found" can also come from a path that does not call ensure_valid_media (a corrupt
  # input file), and must not fall back to INTERNAL.
  ("moov atom not found",         "SOURCE_FILE_CORRUPT", "Fichier vidéo corrompu ou incomplet."),
  ("invalide ou incomplet",       "SOURCE_FILE_CORRUPT", "Fichier vidéo/audio corrompu ou incomplet."),
]

# error_kind: every business code is either 'transient' (a retry may work) or 'permanent' (the same
# request will fail until the user changes something).
_PERMANENT_CODES = {
  "SOURCE_PRIVATE", "SOURCE_UNSUPPORTED", "SOURCE_UNAVAILABLE", "RANGE_REQUIRED", "VIDEO_TOO_LONG",
  "RANGE_UNSUPPORTED_PLATFORM", "QUOTA_EXCEEDED",
  # Retrying at once is pointless while the billing breaker or a budget cap is active: it takes an
  # admin action or the next day or month.
  "PROVIDER_BILLING_EXHAUSTED", "BUDGET_CAP_REACHED",
  # Montage: subtitle preparation failed on a code or data error (an unavailable AI keeps
  # AI_UNAVAILABLE). The same attempt would fail again, and must not be paid again.
  "SUBTITLES_FAILED",
}


def error_kind_for_code(code: str) -> str:
  """'permanent' if the SAME request cannot succeed without the user changing something, otherwise
  'transient' (network, overloaded AI, corrupt file)."""
  return "permanent" if code in _PERMANENT_CODES else "transient"


def map_download_error(raw: str) -> ClipperError:
  low = raw.lower()
  for pattern, code, message in _KNOWN_PATTERNS:
    if pattern in low:
      return ClipperError(code, message)
  return ClipperError("INTERNAL", "Le téléchargement a échoué. Réessaie, ou contacte le support si ça persiste.")


_CHECK_LINK = "Vérifie le lien."


def map_read_error(raw: str) -> ClipperError:
  """What a person is told when a LINK cannot be read (preview, probe, launch). The technical text
  of yt-dlp stays in the server logs: it is never part of the message."""
  low = raw.lower()
  if "http error 404" in low or "does not exist" in low:
    return ClipperError("SOURCE_UNAVAILABLE", "Cette vidéo est introuvable.", action=_CHECK_LINK)
  known = map_download_error(raw)
  if known.message == _INSTAGRAM_EMPTY:
    return ClipperError(known.code, known.message, action="Réessaie dans quelques instants.")
  if known.code in ("SOURCE_PRIVATE", "SOURCE_UNAVAILABLE", "SOURCE_UNSUPPORTED"):
    return ClipperError(known.code, known.message, action=_CHECK_LINK)
  if known.code == "PLATFORM_BLOCKED" or any(sign in low for sign in ("timed out", "timeout", "connection refused", "socks")):
    return ClipperError("PLATFORM_BLOCKED", "La plateforme ne répond pas ou bloque l'accès pour le moment.",
                        action="Réessaie plus tard.")
  return ClipperError("SOURCE_UNSUPPORTED", "Impossible de lire cette vidéo.", action=_CHECK_LINK)


# What says that no more money can be spent, so that retrying cannot work. Checked against the
# providers' error pages on 2026-11-30 (docs/erreurs_ia_et_alertes.md). Never "quota", "billing" or
# "RESOURCE_EXHAUSTED" alone: Gemini also uses them for an ordinary rate limit.
_EXHAUSTED_MARKERS = (
  "prepayment credits are depleted",          # Gemini, HTTP 402 (429 before September 2026)
  "insufficient_quota",                       # OpenAI, error.type of its billing errors
  "credit_balance_exhausted",                 # OpenAI error.code, and the three below
  "organization_spend_limit_exceeded",
  "project_spend_limit_exceeded",
  "organization_usage_limit_exceeded",
  "billing_hard_limit_reached",
  "insufficient balance", "insufficient credit", "insufficient funds",
)
# The HTTP status as both SDKs write it first: "402 RESOURCE_EXHAUSTED. {...}" (google-genai),
# "Error code: 429 - {...}" (openai). A number further in the text is not a status.
_HTTP_STATUS = re.compile(r"^\s*(?:error(?: code)?:?\s+)?(\d{3})\b", re.IGNORECASE)


def _http_status(raw: str) -> int | None:
  found = _HTTP_STATUS.match(raw)
  return int(found.group(1)) if found else None


def is_billing_exhausted(raw: str) -> bool:
  low = raw.lower()
  status = _http_status(raw)
  if status == 402 or any(marker in low for marker in _EXHAUSTED_MARKERS):
    return True
  return status == 403 and "outstanding balance" in low    # Gemini, unpaid project


def map_ai_error(raw: str, provider: str) -> ClipperError:
  low = raw.lower()
  if is_billing_exhausted(raw):
    print(f"[ai] {provider} : crédits ou plafond de dépense épuisés — {raw[:500]}")
    # A dedicated code rather than AI_UNAVAILABLE, which would suggest a passing problem. It opens the
    # billing breaker, which blocks every NEW analysis until an admin rearms it.
    return ClipperError(
      "PROVIDER_BILLING_EXHAUSTED",
      f"Solde {provider} épuisé : le service d'analyse IA est suspendu en attente d'un réarmement par l'équipe.",
      action="Réessaie plus tard.",
      is_payment_exhausted=True,
      provider=provider,
    )
  if _http_status(raw) == 429 or "rate limit" in low:
    return ClipperError("AI_UNAVAILABLE", f"{provider} est surchargé, réessaie plus tard.")
  for pattern, code, message in _KNOWN_PATTERNS:
    if pattern in low:
      return ClipperError(code, message)
  return ClipperError("AI_UNAVAILABLE", f"Erreur {provider} inattendue. Réessaie plus tard.")
