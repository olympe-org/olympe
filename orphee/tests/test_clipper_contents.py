import json

from app.services.clipper_contents import clean_model_text, normalize_hashtag, normalize_hashtags, parse_contents_response

RANGE_DURATION = 3600.0


def _seg(start, end, **overrides):
  seg = {"start": start, "end": end, "start_visual": "vu au début", "end_visual": "vu à la fin"}
  seg.update(overrides)
  return seg


def _solo(start=100.0, end=170.0, score=80, **overrides):
  item = {
    "format": "solo",
    "segments": [_seg(start, end)],
    "category": "Drôle",
    "display_title": "Un titre",
    "display_description": "Une description affichage",
    "publish_title": "Un titre",
    "publish_hook": "Un hook",
    "publish_description": "Une description",
    "publish_hashtags": ["clip"],
    "score": score,
    "reason": "parce que",
  }
  item.update(overrides)
  return item


def _compilation(segments=None, score=80, **overrides):
  item = {
    "format": "compilation",
    "theme": "Un thème",
    "segments": segments or [_seg(10.0, 40.0), _seg(100.0, 132.0)],
    "category": "Tension",
    "display_title": "Une compil",
    "display_description": "Une description affichage",
    "publish_title": "Une compil",
    "publish_hook": "Un hook",
    "publish_description": "Une description",
    "publish_hashtags": ["clip"],
    "score": score,
  }
  item.update(overrides)
  return item


def _short(start=10.0, end=30.0, score=90, **overrides):
  item = {
    "format": "short",
    "segments": [_seg(start, end)],
    "category": "Surprise",
    "display_title": "Un short",
    "display_description": "Une description affichage",
    "publish_title": "Un short",
    "publish_hook": "Un hook",
    "publish_description": "Une description",
    "publish_hashtags": ["clip"],
    "score": score,
  }
  item.update(overrides)
  return item


def _wrap(*items):
  return json.dumps({"contents": list(items)})


# ── Structure globale ────────────────────────────────────────────────────────

def test_empty_contents_list_is_valid():
  out = parse_contents_response(_wrap(), RANGE_DURATION)
  assert out == []


def test_malformed_json_returns_none():
  assert parse_contents_response("pas du json", RANGE_DURATION) is None


def test_missing_contents_key_returns_none():
  assert parse_contents_response(json.dumps({"other": []}), RANGE_DURATION) is None


def test_contents_not_a_list_returns_none():
  assert parse_contents_response(json.dumps({"contents": "oops"}), RANGE_DURATION) is None


def test_bare_array_without_contents_wrapper_returns_none():
  # Ancien format (v1) : un tableau nu n'est plus valide, doit déclencher un retry.
  assert parse_contents_response(json.dumps([_solo()]), RANGE_DURATION) is None


# ── Validation par contenu (écarté en silence, pas de retry) ────────────────

def test_valid_solo_is_accepted_and_category_mapped():
  out = parse_contents_response(_wrap(_solo()), RANGE_DURATION)
  assert len(out) == 1
  assert out[0]["category"] == "funny"
  assert out[0]["format"] == "solo"


def test_invalid_item_is_dropped_but_valid_sibling_is_kept():
  bad = _solo(start=100.0, end=110.0)  # trop court (10s) pour un solo
  good = _solo(start=500.0, end=570.0, score=85)
  out = parse_contents_response(_wrap(bad, good), RANGE_DURATION)
  assert len(out) == 1
  assert out[0]["score"] == 85


def test_unknown_format_is_dropped():
  bad = _solo(format="trailer")
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_unknown_category_label_is_dropped():
  bad = _solo(category="Catégorie inventée")
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_score_below_65_is_dropped():
  # Seuil v2 (65, abaissé depuis 70 — prompt v1 trop sévère, cf. conversation).
  bad = _solo(score=64)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_score_exactly_65_is_accepted():
  ok = _solo(score=65)
  assert len(parse_contents_response(_wrap(ok), RANGE_DURATION)) == 1


def test_segment_end_past_range_duration_is_dropped():
  bad = _solo(start=RANGE_DURATION - 10, end=RANGE_DURATION + 10)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_segment_negative_start_is_dropped():
  bad = _solo(start=-5.0, end=65.0)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_segment_end_before_start_is_dropped():
  bad = _solo(start=100.0, end=90.0)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_segment_missing_start_visual_is_dropped():
  # v3 (brief qualité) : start_visual/end_visual obligatoires, même logique
  # structurelle que start/end.
  bad = _solo()
  bad["segments"] = [{"start": 100.0, "end": 170.0, "start_visual": "", "end_visual": "x"}]
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_segment_missing_end_visual_is_dropped():
  bad = _solo()
  bad["segments"] = [{"start": 100.0, "end": 170.0, "start_visual": "x"}]
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_segment_start_visual_and_end_visual_are_kept_on_accepted_content():
  ok = _solo(start=100.0, end=170.0)
  ok["segments"] = [_seg(100.0, 170.0, start_visual="il entre dans la pièce", end_visual="il claque la porte")]
  out = parse_contents_response(_wrap(ok), RANGE_DURATION)
  assert out[0]["segments"][0]["start_visual"] == "il entre dans la pièce"
  assert out[0]["segments"][0]["end_visual"] == "il claque la porte"


def test_missing_publish_fields_is_dropped():
  bad = _solo()
  del bad["publish_hook"]
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_missing_display_fields_is_dropped():
  bad = _solo()
  del bad["display_description"]
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


# ── Règles solo (62-180s) ───────────────────────────────────────────────────

def test_solo_under_62_seconds_is_dropped():
  bad = _solo(start=0.0, end=61.9)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_solo_over_180_seconds_is_dropped():
  bad = _solo(start=0.0, end=181.0)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_solo_with_two_segments_is_dropped():
  bad = _solo()
  bad["segments"] = [_seg(10.0, 60.0), _seg(100.0, 115.0)]
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


# ── compilation : abandonnée pour la V1 (contents-v4, brief qualité) ──────
# FORMATS ne contient plus "compilation" : rejetée au premier filtre, quelle
# que soit la validité de ses segments — la validation COMPILATION_* propre
# (clipper_contents._validate_content) reste dans le code, dormante, pour
# une réintroduction plus tard sans retoucher le modèle de données.

def test_compilation_is_always_dropped_even_with_otherwise_valid_segments():
  ok_otherwise = _compilation(segments=[_seg(10.0, 50.0), _seg(100.0, 142.0)])  # 40+42=82, valide hors format
  assert parse_contents_response(_wrap(ok_otherwise), RANGE_DURATION) == []


# ── Règles short (15-59s, score >= 80 — seuil v2, abaissé depuis 85) ───────

def test_short_valid_is_accepted():
  ok = _short(start=10.0, end=40.0, score=80)
  assert len(parse_contents_response(_wrap(ok), RANGE_DURATION)) == 1


def test_short_under_score_80_is_dropped_even_if_above_65():
  bad = _short(score=75)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_short_at_60_seconds_is_dropped_not_a_short_anymore():
  bad = _short(start=0.0, end=60.0)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


def test_short_under_15_seconds_is_dropped():
  bad = _short(start=0.0, end=10.0)
  assert parse_contents_response(_wrap(bad), RANGE_DURATION) == []


# ── monetizable ──────────────────────────────────────────────────────────────

def test_solo_is_monetizable():
  out = parse_contents_response(_wrap(_solo(start=0.0, end=70.0)), RANGE_DURATION)
  assert out[0]["monetizable"] is True


def test_short_is_never_monetizable():
  out = parse_contents_response(_wrap(_short(start=0.0, end=59.0, score=90)), RANGE_DURATION)
  assert out[0]["monetizable"] is False


# ── Dédoublonnage des chevauchements ─────────────────────────────────────────

def test_overlapping_segments_keep_the_higher_score():
  low = _solo(start=100.0, end=170.0, score=72)
  high = _solo(start=150.0, end=220.0, score=90)  # chevauche [150,170] avec `low`
  out = parse_contents_response(_wrap(low, high), RANGE_DURATION)
  assert len(out) == 1
  assert out[0]["score"] == 90


def test_non_overlapping_segments_are_both_kept():
  first = _solo(start=100.0, end=170.0, score=72)
  second = _solo(start=500.0, end=570.0, score=90)
  out = parse_contents_response(_wrap(first, second), RANGE_DURATION)
  assert len(out) == 2


def test_result_sorted_by_score_descending():
  low = _solo(start=100.0, end=170.0, score=72)
  high = _solo(start=500.0, end=570.0, score=95)
  out = parse_contents_response(_wrap(low, high), RANGE_DURATION)
  assert [c["score"] for c in out] == [95, 72]


# ── Hashtags : format homogène (brief qualité, suite, 2026-11-17) ──────────
# Un run sur deux renvoyait les hashtags sans "#" — forcé programmatiquement
# plutôt que de compter uniquement sur le prompt.

def test_normalize_hashtag_adds_missing_hash():
  assert normalize_hashtag("clutch") == "#clutch"


def test_normalize_hashtag_keeps_existing_hash():
  assert normalize_hashtag("#clutch") == "#clutch"


def test_normalize_hashtag_strips_whitespace_before_checking():
  assert normalize_hashtag("  clutch  ") == "#clutch"


def test_parse_contents_response_normalizes_hashtags_without_hash():
  ok = _solo(publish_hashtags=["clutch", "#gameplay", "win"])
  out = parse_contents_response(_wrap(ok), RANGE_DURATION)
  assert out[0]["publish_hashtags"] == ["#clutch", "#gameplay", "#win"]


# ── normalize_hashtags : casse cohérente + déduplication (brief qualité,
# suite, 2026-11-18) ─────────────────────────────────────────────────────

def test_normalize_hashtag_lowercases():
  assert normalize_hashtag("#MrBeast") == "#mrbeast"


def test_normalize_hashtags_deduplicates_case_insensitively():
  assert normalize_hashtags(["#MrBeast", "mrbeast", "#MRBEAST", "clutch"]) == ["#mrbeast", "#clutch"]


def test_normalize_hashtags_keeps_first_seen_order():
  assert normalize_hashtags(["win", "clutch", "win"]) == ["#win", "#clutch"]


def test_normalize_hashtags_handles_none_and_empty():
  assert normalize_hashtags(None) == []
  assert normalize_hashtags([]) == []


def test_parse_contents_response_deduplicates_hashtags_differing_only_by_case():
  ok = _solo(publish_hashtags=["Clutch", "#CLUTCH", "gameplay"])
  out = parse_contents_response(_wrap(ok), RANGE_DURATION)
  assert out[0]["publish_hashtags"] == ["#clutch", "#gameplay"]


# ── clean_model_text : entités HTML cassées renvoyées par un modèle ───────
# Constaté en pratique (brief qualité, suite, 2026-11-17) : "ar&egrave;ne",
# "c&e9l&e9brer" dans verify_what_happens — ni notre pipeline (html.escape()
# ne touche jamais l'accentué) ni une API ne produisent ça ; c'est la
# sortie BRUTE du modèle qu'il faut désinfecter par sécurité.

def test_clean_model_text_decodes_valid_named_entities():
  assert clean_model_text("ar&egrave;ne") == "arène"
  assert clean_model_text("for&ecirc;t") == "forêt"
  assert clean_model_text("c&eacute;l&eacute;brer") == "célébrer"


def test_clean_model_text_decodes_bare_hex_fragment_without_semicolon():
  # "&e9" sans "#" n'est pas une entité HTML valide, mais 0xE9 est le code
  # Latin-1 de é — observé tel quel (pas de ";") dans une vraie réponse.
  assert clean_model_text("effr&e9n&e9e") == "effrénée"


def test_clean_model_text_decodes_bare_hex_fragment_with_semicolon():
  assert clean_model_text("caf&e9;") == "café"


def test_clean_model_text_is_idempotent_on_clean_text():
  assert clean_model_text("un texte déjà propre") == "un texte déjà propre"


def test_clean_model_text_handles_none_and_empty():
  assert clean_model_text(None) is None
  assert clean_model_text("") == ""


def test_clean_model_text_does_not_corrupt_valid_named_entity_prefix():
  # "ea" (les 2 premiers caractères de "eacute") ressemble à de l'hexa —
  # vérifie que html.unescape() tourne AVANT le repli bare-hex, pour ne
  # jamais le confondre avec le motif cassé.
  assert clean_model_text("&eacute;t&eacute;") == "été"


def test_clean_model_text_never_corrupts_correctly_accented_french_text():
  """Incident réel (2026-11-18) : des accents abîmés ("app t" pour "appât",
  "premiere", "libenrant") et des espaces manquants ("dèsla", "labataille",
  "parun") dans verify_what_happens. Vérifié : le MÊME texte (même mots,
  mêmes accents) apparaît correctement orthographié ailleurs sur la même
  source (display_description, produite par le même clean_model_text) —
  donc pas un bug de cette fonction, confirmé ici sur un texte déjà propre
  reprenant exactement les mots incriminés : aucune corruption, aucune
  espace supprimée."""
  sample = (
    "Un appât attire les participants vers la première zone en libérant un piège. "
    "Dès la bataille, les joueurs fuient par un passage secret, étonnés et énervés."
  )
  assert clean_model_text(sample) == sample


def test_clean_model_text_preserves_full_french_accent_set():
  sample = "éèàâîôûçùëïü ÉÈÀÂÎÔÛÇÙËÏÜ œ Œ"
  assert clean_model_text(sample) == sample


def test_parse_contents_response_cleans_html_entities_in_all_text_fields():
  ok = _solo(
    display_title="ar&egrave;ne", display_description="c&e9l&e9brer la victoire",
    publish_title="dans la for&ecirc;t", publish_hook="attention &agrave; l'ar&egrave;ne",
    publish_description="une embuscade &agrave; l'aube",
  )
  ok["segments"][0]["start_visual"] = "il entre dans l'ar&egrave;ne"
  out = parse_contents_response(_wrap(ok), RANGE_DURATION)
  assert out[0]["display_title"] == "arène"
  assert out[0]["display_description"] == "célébrer la victoire"
  assert out[0]["publish_title"] == "dans la forêt"
  assert out[0]["publish_hook"] == "attention à l'arène"
  assert out[0]["publish_description"] == "une embuscade à l'aube"
  assert out[0]["segments"][0]["start_visual"] == "il entre dans l'arène"
