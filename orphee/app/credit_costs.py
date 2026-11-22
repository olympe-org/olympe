"""The credit cost of each action, returned BEFORE launching it, so the front hard-codes no cost.

Values come from the admin settings (`credit_cost_<action>`), falling back to the defaults below.

IMPORTANT: the consumption rule is NOT changed here. Today only an AI analysis debits credits
(1 per successful analysis, period quota first then bonus: see clipper_store); renders, subtitles and
downloads are free (they have limits, not credit costs). The final grid is not decided yet:
`charged` says whether an action really debits credits today, and the `credit_cost_*` settings are
declared "not wired" in the admin (read-only) until consumption reads them, so a cost different from
the one debited is never shown."""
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
PER = {"analysis": "analysis", "render": "render", "subtitles_per_clip": "subtitled_clip", "download": "download"}
# Does the action debit credits today? (stays as is until the grid is decided)
CHARGED_TODAY = {"analysis": True, "render": False, "subtitles_per_clip": False, "download": False}


def setting_key(action: str) -> str:
  return f"credit_cost_{action}"


def defaults() -> dict[str, int]:
  return {"analysis": config.CLIPPER_ANALYSIS_CREDIT_COST, "render": 0, "subtitles_per_clip": 0, "download": 0}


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
