"""The credit cost of each action, returned BEFORE launching it, so the front hard-codes no cost.

Values come from the admin settings (`credit_cost_<action>`), falling back to the defaults below.

Only an AI analysis debits credits: `credit_cost_analysis` credits PER MINUTE analysed, rounded up to
the minute, period quota first then bonus (see clipper_store). Renders, subtitles and downloads are free
(they have limits, not credit costs). `analysis_credits` is the ONE function that prices an analysis: the
launch check, the announced cost and the debit all use its result, which is stored on the source when it is
launched. The `credit_cost_*` settings are read-only in the admin (the grid is set in code or by
environment), so a cost different from the one debited is never shown."""
import math
from typing import Optional

from . import admin_settings, config

ACTIONS = ("analysis", "render", "subtitles_per_clip", "download")

LABELS = {
  "analysis": "Analyse IA d'une vidéo",
  "render": "Rendu d'une vidéo",
  "subtitles_per_clip": "Sous-titres d'un clip",
  "download": "Téléchargement d'une vidéo",
}
# What the cost is "per": an analysis, a render, a subtitled clip, a download.
PER = {"analysis": "minute", "render": "render", "subtitles_per_clip": "subtitled_clip", "download": "download"}
# Does the action debit credits?
CHARGED_TODAY = {"analysis": True, "render": False, "subtitles_per_clip": False, "download": False}


def analysis_minutes(seconds: float) -> int:
  """Minutes counted for `seconds` of video: rounded up to the minute (a started minute is due)."""
  return math.ceil(round(seconds, 3) / 60) if seconds > 0 else 0


def analysis_seconds(start: Optional[float], end: Optional[float], duration: Optional[float]) -> Optional[float]:
  """What an analysis counts: the range asked (`end - start`), else the whole video; None if unknown."""
  if start is not None and end is not None:
    return float(end) - float(start)
  return float(duration) if duration else None


def analysis_credits(seconds: float, per_minute: int) -> int:
  """THE price of an analysis of `seconds`: `per_minute` credits per minute, rounded up to the minute."""
  return analysis_minutes(seconds) * per_minute


async def analysis_quote(seconds: float) -> dict:
  per_minute = await cost_of("analysis")
  return {"seconds": seconds, "minutes": analysis_minutes(seconds), "credits_per_minute": per_minute,
          "credits": analysis_credits(seconds, per_minute)}


def setting_key(action: str) -> str:
  return f"credit_cost_{action}"


def defaults() -> dict[str, int]:
  return {"analysis": config.CLIPPER_ANALYSIS_CREDITS_PER_MINUTE, "render": 0, "subtitles_per_clip": 0, "download": 0}


async def cost_of(action: str) -> int:
  return int(await admin_settings.get_effective(setting_key(action), defaults()[action]))


async def costs() -> dict[str, int]:
  return {action: await cost_of(action) for action in ACTIONS}


def action_view(action: str, credits: int) -> dict:
  return {"credits": credits, "label": LABELS[action], "per": PER[action], "charged": CHARGED_TODAY[action]}


def quote_render(table: dict[str, int], clips: int, subtitled_clips: int) -> dict:
  """The cost of a render of `clips` clips, `subtitled_clips` of them with subtitles."""
  lines = [
    {"action": "render", "quantity": 1, "credits": table["render"]},
    {"action": "subtitles_per_clip", "quantity": subtitled_clips, "credits": table["subtitles_per_clip"] * subtitled_clips},
  ]
  return {"clips": clips, "subtitled_clips": subtitled_clips, "credits": sum(line["credits"] for line in lines), "breakdown": lines}


async def table_view(clips: Optional[int] = None, subtitled_clips: Optional[int] = None) -> dict:
  table = await costs()
  view = {"unit": "credits", "actions": {action: action_view(action, table[action]) for action in ACTIONS}}
  if clips is not None:
    view["render_quote"] = quote_render(table, clips, min(subtitled_clips or 0, clips))
  return view
