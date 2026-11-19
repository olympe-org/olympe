from app.services.clipper_validation import resolve_audio_language

TRACKS = [
  {"code": "en", "label": "anglais", "is_original": True},
  {"code": "fr", "label": "français", "is_original": False},
  {"code": "es", "label": "espagnol", "is_original": False},
]


def test_no_request_uses_original():
  used, fallback = resolve_audio_language(None, TRACKS)
  assert used == "en"
  assert fallback is False


def test_requested_track_exists():
  used, fallback = resolve_audio_language("fr", TRACKS)
  assert used == "fr"
  assert fallback is False


def test_requested_track_missing_falls_back_to_original():
  used, fallback = resolve_audio_language("de", TRACKS)
  assert used == "en"
  assert fallback is True


def test_single_implicit_track_no_request():
  used, fallback = resolve_audio_language(None, [{"code": None, "label": "piste originale", "is_original": True}])
  assert used is None
  assert fallback is False


def test_single_implicit_track_with_request_falls_back():
  used, fallback = resolve_audio_language("fr", [{"code": None, "label": "piste originale", "is_original": True}])
  assert used is None
  assert fallback is True


def test_empty_tracks_list_does_not_crash():
  used, fallback = resolve_audio_language("fr", [])
  assert used is None
  assert fallback is True
