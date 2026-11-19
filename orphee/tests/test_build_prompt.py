from app.services.prompts.clipper_moments import build_prompt, build_prompt_v3


def _prompt(**kwargs):
  defaults = dict(platform="youtube", creator="Chaîne test", video_title="Titre test", duration_seconds=120.0)
  defaults.update(kwargs)
  return build_prompt(**defaults)


def _prompt_v3(**kwargs):
  defaults = dict(platform="youtube", creator="Chaîne test", video_title="Titre test", duration_seconds=120.0)
  defaults.update(kwargs)
  return build_prompt_v3(**defaults)


def test_no_output_language_defaults_to_spoken_language_instruction():
  p = _prompt()
  assert "dans la langue parlée dans la vidéo" in p
  assert "{output_language_instruction}" not in p


def test_output_language_overrides_instruction():
  p = _prompt(output_language="français")
  assert "Rédige `title`, `hook` et `description` en français." in p
  assert "dans la langue parlée dans la vidéo" not in p


def test_no_placeholders_left_unsubstituted():
  p = _prompt(output_language="espagnol", transcript_text="bonjour", chat_peaks=[{"start": 5.0}])
  for placeholder in (
    "{platform}", "{creator}", "{video_title}", "{duration_seconds}",
    "{optional_transcript_block}", "{optional_chat_peaks_block}",
    "{chat_signal_line}", "{output_language_instruction}",
  ):
    assert placeholder not in p


def test_json_example_braces_survive_untouched():
  p = _prompt()
  assert '"contents": [' in p
  assert '{ "start": 123.4, "end": 201.0 }' in p


# ── v3 (brief qualité : start_visual/end_visual + display_*/publish_*) ─────

def test_v3_no_placeholders_left_unsubstituted():
  p = _prompt_v3(output_language="espagnol", site_language="français", transcript_text="bonjour", chat_peaks=[{"start": 5.0}])
  for placeholder in (
    "{platform}", "{creator}", "{video_title}", "{duration_seconds}",
    "{optional_transcript_block}", "{optional_chat_peaks_block}",
    "{chat_signal_line}", "{output_language_instruction}", "{site_language_instruction}",
  ):
    assert placeholder not in p


def test_v3_defaults_site_language_to_francais_when_unset():
  p = _prompt_v3()
  assert "Rédige ces champs en français." in p


def test_v3_mentions_start_visual_and_end_visual():
  p = _prompt_v3()
  assert "start_visual" in p
  assert "end_visual" in p


def test_v3_output_example_uses_display_and_publish_fields():
  p = _prompt_v3()
  assert '"display_title"' in p
  assert '"publish_title"' in p
  assert '"publish_hashtags"' in p


def test_v3_instructs_checking_text_matches_the_right_timecode():
  p = _prompt_v3()
  assert "pas un autre moment de la vidéo" in p
