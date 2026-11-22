"""What a change to a source would cost the user, worded so the front can show THE confirmation.

The text comes from here and is never written by hand in the front. Nothing is deleted: what is
"removed" is only marked (date and reason) and stays in the database; the sentences only describe
what the user will no longer see.

    {"requires_confirmation": true,
     "impacts": [{"code": "selections_discarded", "count": 3, "message": "Changer de vidéo va retirer tes 3 passages."}],
     "kept":    [{"code": "montage_style", "message": "Ton style de montage est conservé."}],
     "confirmation_message": "Changer de vidéo va retirer tes 3 passages. Ton style de montage est conservé. Continuer ?"}"""
from typing import Optional

REPLACE, REMOVE, RANGE = "replace", "remove", "range"

_LEAD = {REPLACE: "Changer de vidéo", REMOVE: "Retirer cette vidéo", RANGE: "Changer la plage d'analyse"}


def _passages(count: int) -> str:
  return "ton passage" if count == 1 else f"tes {count} passages"


def _credits(count: int) -> str:
  return f"{count} crédit" if count == 1 else f"{count} crédits"


def build(action: str, selections: int, analysed: bool, credits: Optional[int], style_kept: bool) -> dict:
  """Describe the consequences of `action` on a source.

  `selections`: the source's active passages; `analysed`: it already has an analysis;
  `credits`: the cost of a new analysis; `style_kept`: the project has a montage style."""
  lead = _LEAD[action]
  impacts: list[dict] = []
  kept: list[dict] = []

  if action in (REPLACE, REMOVE):
    if selections:
      impacts.append({"code": "selections_discarded", "count": selections,
                      "message": f"{lead} va retirer {_passages(selections)}."})
    if analysed:
      impacts.append({"code": "analysis_detached", "message": "L'analyse de cette vidéo ne sera plus rattachée au projet."})
    if style_kept and impacts:
      kept.append({"code": "montage_style", "message": "Ton style de montage est conservé."})
  elif analysed:
    cost = f" ({_credits(credits)})" if credits else ""
    impacts.append({"code": "analysis_outdated", "credits": credits,
                    "message": f"{lead} demande une nouvelle analyse{cost}."})

  if analysed and impacts:
    kept.append({"code": "analysis_history", "message": "Les moments de l'ancienne analyse restent dans l'historique."})

  sentences = [item["message"] for item in (*impacts, *kept)]
  return {
    "requires_confirmation": bool(impacts),
    "impacts": impacts,
    "kept": kept,
    "confirmation_message": " ".join([*sentences, "Continuer ?"]) if impacts else None,
  }
