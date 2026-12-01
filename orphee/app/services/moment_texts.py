"""Effective texts of a content: when verify corrected it, the corrected texts win, display_* and
publish_* alike. Gemini's raw texts stay in the database."""

CORRECTED_STATUS = "verified_corrected"


def effective_texts(moment: dict) -> dict:
  corrected = moment.get("verify_status") == CORRECTED_STATUS

  def pick(corrected_field: str, original):
    return (moment.get(corrected_field) or original) if corrected else original

  return {
    "display_title":       pick("verify_corrected_display_title", moment.get("display_title")),
    "display_description": pick("verify_corrected_display_description", moment.get("display_description")),
    "publish_title":       pick("verify_corrected_publish_title", moment.get("publish_title")),
    "publish_hook":        pick("verify_corrected_publish_hook", moment.get("publish_hook")),
    "publish_description": pick("verify_corrected_publish_description", moment.get("publish_description")),
    "publish_hashtags":    pick("verify_corrected_publish_hashtags", moment.get("publish_hashtags")) or [],
  }
