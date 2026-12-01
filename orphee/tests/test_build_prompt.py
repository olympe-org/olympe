from app.services.prompts.clipper_moments import build_prompt

PLACEHOLDERS = (
  "{platform}", "{creator}", "{video_title}", "{duration_seconds}", "{optional_transcript_block}",
  "{optional_chat_peaks_block}", "{chat_signal_line}", "{output_language_instruction}", "{site_language_instruction}",
)


def _prompt(**kwargs):
  defaults = dict(platform="youtube", creator="Chaîne test", video_title="Titre test", duration_seconds=120.0)
  defaults.update(kwargs)
  return build_prompt(**defaults)


def test_no_output_language_defaults_to_spoken_language_instruction():
  assert "dans la langue parlée dans la vidéo" in _prompt()


def test_output_language_overrides_instruction():
  prompt = _prompt(output_language="français")
  assert "en français." in prompt and "dans la langue parlée dans la vidéo" not in prompt


def test_no_placeholders_left_unsubstituted():
  prompt = _prompt(output_language="espagnol", site_language="français", transcript_text="bonjour", chat_peaks=[{"start": 5.0}])
  for placeholder in PLACEHOLDERS:
    assert placeholder not in prompt


def test_json_example_braces_survive_untouched():
  prompt = _prompt()
  assert '"contents": [' in prompt and '{ "start": 123.4, "end": 201.0' in prompt


def test_site_language_defaults_to_french():
  assert "Rédige ces champs en français." in _prompt()


def test_segments_carry_visual_boundaries():
  prompt = _prompt()
  assert "start_visual" in prompt and "end_visual" in prompt


def test_output_example_uses_display_and_publish_fields():
  prompt = _prompt()
  for field in ('"display_title"', '"publish_title"', '"publish_hashtags"'):
    assert field in prompt


def test_instructs_checking_that_the_text_matches_the_timecode():
  assert "et pas un autre moment" in _prompt()
