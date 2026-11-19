"""Quota d'espace par utilisateur (éviction, jamais de blocage) et limite
d'usage des rendus par jour.

Quota : 2 Go par défaut pour les rendus finaux conservés sur le serveur,
réglable globalement (`storage_user_quota_gb`) et par utilisateur
(`orphee_users.storage_quota_bytes`). Il ne bloque JAMAIS un rendu : quand un
lot de rendus termine et que l'utilisateur dépasse son quota, les fichiers de
ses rendus les PLUS ANCIENS sont supprimés (statut « retirée du serveur »,
métadonnées et scène conservées, bouton « Régénérer »), jusqu'à repasser sous
le quota. Jamais un rendu de moins de 24 h, jamais un rendu en cours de
téléchargement, jamais un rendu du lot qui vient de se terminer ; si ça ne
suffit pas, le dépassement est toléré. Un seul mail récapitulatif par éviction.

Limite d'usage : nombre maximal de rendus par jour (heure de Paris),
désactivée par défaut (0 = illimité), globale + surcharge par utilisateur,
pour réagir à un abus. Un lot est accepté ou refusé EN ENTIER."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from ..pg import fetch_all, fetch_one
from ..services import email
from ..services.clipper_errors import ClipperError
from . import retention
from .settings import GB, Policy, load_policy

DAY_TIMEZONE = ZoneInfo("Europe/Paris")
RENDER_LIMIT_REACHED = "RENDER_LIMIT_REACHED"


# ── Quota ────────────────────────────────────────────────────────────────────

def effective_quota_bytes(user: dict, policy: Policy) -> int:
  """0 = pas de quota. La surcharge de l'utilisateur prime sur la valeur globale."""
  override = user.get("storage_quota_bytes")
  return int(override) if override is not None else policy.user_quota_bytes


async def used_bytes(user_id: str) -> int:
  row = await fetch_one(
    """
    SELECT (
      (SELECT coalesce(sum(file_size_bytes), 0) FROM orphee_montage_renders
        WHERE user_id = %(u)s AND status = 'done' AND file_state = 'available')
      + (SELECT coalesce(sum(file_size_bytes), 0) FROM orphee_jobs
        WHERE user_id = %(u)s AND status = 'done' AND file_state = 'available')
    )::bigint AS total
    """,
    {"u": user_id},
  )
  return int(row["total"])


@dataclass
class EvictionResult:
  evicted: list[str]
  freed_bytes: int
  over_quota_bytes: int      # dépassement restant (toléré) après éviction
  mail_sent: bool = False


async def evict_for_user(user: dict, protected_render_ids: list[str], policy: Optional[Policy] = None) -> EvictionResult:
  policy = policy or await load_policy()
  quota = effective_quota_bytes(user, policy)
  user_id = str(user["id"])
  if quota <= 0:
    return EvictionResult([], 0, 0)
  over = await used_bytes(user_id) - quota
  if over <= 0:
    return EvictionResult([], 0, 0)

  protected = {str(i) for i in protected_render_ids}
  evicted: list[str] = []
  freed = 0
  # Les plus anciens d'abord ; la fonction de recherche exclut déjà les
  # rendus de moins de `eviction_min_age_hours` et ceux en cours de lecture.
  candidates = [("render", r) for r in await retention.find_expired_renders(0, user_id=user_id, only_before_age_hours=policy.eviction_min_age_hours)]
  candidates += [("job", r) for r in await retention.find_expired_jobs(0, user_id=user_id, only_before_age_hours=policy.eviction_min_age_hours)]
  candidates.sort(key=lambda c: c[1]["finished_at"])        # rendus et téléchargements simples, les plus anciens d'abord
  for kind, row in candidates:
    if freed >= over:
      break
    if str(row["id"]) in protected:
      continue
    purge = retention.purge_render_files if kind == "render" else retention.purge_job_files
    result = await purge([row], "quota", "evicted")
    if result.items:
      evicted.append(str(row["id"]))
      freed += int(row.get("file_size_bytes") or result.freed_bytes or 0)
  mail_sent = False
  if evicted:
    try:
      await email.send_render_eviction_notice(user_id, len(evicted))
      mail_sent = True
    except Exception as e:  # le mail ne doit jamais défaire l'éviction
      print(f"[storage] mail d'éviction non envoyé à {user_id} : {e}")
  return EvictionResult(evicted, freed, max(over - freed, 0), mail_sent)


async def get_user(user_id: str) -> Optional[dict]:
  return await fetch_one("SELECT * FROM orphee_users WHERE id = %s", (user_id,))


async def evict_after_batch(user_id: str, batch_render_ids: list[str]) -> Optional[EvictionResult]:
  """Appelé à la clôture d'un lot de rendus (un seul passage, un seul mail)."""
  user = await get_user(user_id)
  if user is None:
    return None
  result = await evict_for_user(user, batch_render_ids)
  if result.evicted:
    print(f"[storage] quota : {len(result.evicted)} ancienne(s) vidéo(s) retirée(s) pour {user_id} "
          f"({result.freed_bytes / 1e6:.0f} Mo libérés, dépassement restant {result.over_quota_bytes / 1e6:.0f} Mo)")
  return result


# ── Limite d'usage ───────────────────────────────────────────────────────────

class RenderLimitReached(ClipperError):
  def __init__(self, limit: int, used: int, requested: int, resets_at: datetime):
    local_reset = resets_at.astimezone(DAY_TIMEZONE)
    when = local_reset.strftime("%H:%M")
    remaining = max(limit - used, 0)
    super().__init__(
      RENDER_LIMIT_REACHED,
      f"Limite de {limit} rendu(s) par jour atteinte ({used} déjà lancé(s) aujourd'hui, {requested} demandé(s)). "
      f"Le compteur se remet à zéro à {when} (heure de Paris).",
      action=(f"Il te reste {remaining} rendu(s) aujourd'hui : relance avec moins d'extraits, ou réessaie après {when}."
              if requested > 1 and remaining else f"Réessaie après {when}."),
    )
    self.limit, self.used, self.requested, self.resets_at = limit, used, requested, resets_at

  def to_dict(self) -> dict:
    return {**super().to_dict(), "limit": self.limit, "used": self.used, "requested": self.requested,
            "resets_at": self.resets_at.isoformat()}


def day_bounds(now: Optional[datetime] = None) -> tuple[datetime, datetime]:
  """[minuit, minuit suivant[ heure de Paris, en UTC."""
  local = (now or datetime.now(timezone.utc)).astimezone(DAY_TIMEZONE)
  start = local.replace(hour=0, minute=0, second=0, microsecond=0)
  end = (start + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
  return start.astimezone(timezone.utc), end.astimezone(timezone.utc)


def effective_daily_limit(user: dict, policy: Policy) -> int:
  """0 = illimité. La surcharge de l'utilisateur (même 0) prime sur la valeur globale."""
  override = user.get("render_daily_limit")
  return int(override) if override is not None else policy.render_daily_limit


async def renders_today(user_id: str, now: Optional[datetime] = None) -> int:
  start, _ = day_bounds(now)
  row = await fetch_one(
    "SELECT count(*)::int AS n FROM orphee_montage_renders WHERE user_id = %s AND created_at >= %s", (user_id, start),
  )
  return int(row["n"])


async def assert_within_daily_limit(user: dict, requested: int = 1, now: Optional[datetime] = None) -> None:
  """Lève RenderLimitReached si `requested` rendus feraient dépasser la limite
  du jour. Tout ou rien pour un lot. Les comptes admin sont exemptés."""
  if user.get("is_admin"):
    return
  policy = await load_policy()
  limit = effective_daily_limit(user, policy)
  if limit <= 0:
    return
  used = await renders_today(str(user["id"]), now)
  if used + requested > limit:
    raise RenderLimitReached(limit, used, requested, day_bounds(now)[1])


# ── Vue utilisateur ──────────────────────────────────────────────────────────

async def list_user_videos(user_id: str, limit: int, offset: int) -> list[dict]:
  """Mes vidéos terminées : rendus (`kind` = render) ET téléchargements simples
  (`kind` = download), du plus récent au plus ancien."""
  return await fetch_all(
    """
    SELECT * FROM (
      SELECT id, 'render' AS kind, title, file_size_bytes, file_state, finished_at, file_deleted_at, file_deleted_reason, duration_seconds
      FROM orphee_montage_renders WHERE user_id = %(u)s AND status = 'done'
      UNION ALL
      SELECT id, 'download' AS kind, title, file_size_bytes, file_state, finished_at, file_deleted_at, file_deleted_reason, duration_seconds
      FROM orphee_jobs WHERE user_id = %(u)s AND status = 'done'
    ) v ORDER BY finished_at DESC NULLS LAST LIMIT %(limit)s OFFSET %(offset)s
    """,
    {"u": user_id, "limit": limit, "offset": offset},
  )


async def set_user_limits(user_id: str, quota_gb: Optional[float], daily_limit: Optional[int],
                          reset_quota: bool, reset_daily_limit: bool) -> Optional[dict]:
  """Surcharges par utilisateur ; `reset_*` remet la valeur globale (NULL)."""
  sets, params = [], []
  if reset_quota or quota_gb is not None:
    sets.append("storage_quota_bytes = %s")
    params.append(None if reset_quota else int(quota_gb * GB))
  if reset_daily_limit or daily_limit is not None:
    sets.append("render_daily_limit = %s")
    params.append(None if reset_daily_limit else int(daily_limit))
  if not sets:
    return await get_user(user_id)
  return await fetch_one(
    f"UPDATE orphee_users SET {', '.join(sets)} WHERE id = %s RETURNING id, username, storage_quota_bytes, render_daily_limit",
    (*params, user_id),
  )
