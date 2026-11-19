import json

from app.services.gemini_verify import _parse_verify_response


def _raw(**overrides) -> str:
  base = {
    "match": True, "worth_a_clip": True, "what_happens": "rien de spécial",
    "corrected_display_title": None, "corrected_display_description": None,
    "corrected_publish_title": None, "corrected_publish_hook": None,
    "corrected_publish_description": None, "corrected_publish_hashtags": None,
  }
  base.update(overrides)
  return json.dumps(base)


def test_missing_required_key_returns_none():
  assert _parse_verify_response(json.dumps({"match": True})) is None


def test_malformed_json_returns_none():
  assert _parse_verify_response("pas du json") is None


def test_minimal_valid_response_is_accepted():
  data = _parse_verify_response(_raw())
  assert data["match"] is True
  assert data["worth_a_clip"] is True
  assert data["what_happens"] == "rien de spécial"


# ── Correction : les 6 champs à la fois (brief qualité, suite) ─────────────

def test_all_six_corrected_fields_are_parsed_together():
  data = _parse_verify_response(_raw(
    match=False, worth_a_clip=True,
    corrected_display_title="Titre FR corrigé",
    corrected_display_description="Description FR corrigée",
    corrected_publish_title="Corrected title",
    corrected_publish_hook="Corrected hook",
    corrected_publish_description="Corrected description",
    corrected_publish_hashtags=["clutch", "#win"],
  ))
  assert data["corrected_display_title"] == "Titre FR corrigé"
  assert data["corrected_display_description"] == "Description FR corrigée"
  assert data["corrected_publish_title"] == "Corrected title"
  assert data["corrected_publish_hook"] == "Corrected hook"
  assert data["corrected_publish_description"] == "Corrected description"
  # Format homogène : "#" ajouté s'il manque, même règle que clipper_contents.
  assert data["corrected_publish_hashtags"] == ["#clutch", "#win"]


def test_empty_corrected_hashtags_list_becomes_none():
  data = _parse_verify_response(_raw(corrected_publish_hashtags=[]))
  assert data["corrected_publish_hashtags"] is None


def test_falsy_corrected_fields_become_none_not_empty_string():
  data = _parse_verify_response(_raw(corrected_display_title=""))
  assert data["corrected_display_title"] is None


# ── worth_a_clip prime sur match (brief qualité, suite) ────────────────────

def test_worth_a_clip_false_is_preserved_even_with_match_false():
  # Une scène banale qui ne correspond pas non plus au texte proposé :
  # worth_a_clip doit rester lisible indépendamment de match, pour que
  # l'appelant (clipper_pipeline._verify_one_content) puisse rejeter plutôt
  # que renommer.
  data = _parse_verify_response(_raw(match=False, worth_a_clip=False))
  assert data["match"] is False
  assert data["worth_a_clip"] is False


# ── entités HTML cassées (brief qualité, suite, 2026-11-17) ────────────────

def test_what_happens_html_entities_are_cleaned():
  data = _parse_verify_response(_raw(what_happens="une fuite effr&e9n&e9e dans la for&ecirc;t"))
  assert data["what_happens"] == "une fuite effrénée dans la forêt"


def test_corrected_fields_html_entities_are_cleaned():
  data = _parse_verify_response(_raw(
    match=False, worth_a_clip=True,
    corrected_display_title="l'ar&egrave;ne en feu", corrected_publish_hook="&agrave; l'ar&egrave;ne !",
  ))
  assert data["corrected_display_title"] == "l'arène en feu"
  assert data["corrected_publish_hook"] == "à l'arène !"
