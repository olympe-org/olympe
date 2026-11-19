from app.services.yt_dlp import list_audio_tracks

# Gabarits basés sur une vraie extraction yt-dlp (vidéo YouTube multi-doublage,
# voir conversation) : language_preference=10 + "original" dans format_note +
# "acont=original:lang=xx" (url-encodé) pour la piste originale ; -1/None +
# "dubbed" + "acont=dubbed:lang=xx" pour les doublages.

def _fmt(language, pref, note, acont, vcodec="none", acodec="opus"):
  return {
    "vcodec": vcodec,
    "acodec": acodec,
    "language": language,
    "language_preference": pref,
    "format_note": note,
    "url": f"https://example.com/video?acont%3D{acont}%3Alang%3D{language}&itag=251",
  }


def test_single_track_video_returns_one_original_track():
  info = {"formats": [_fmt("en", None, "default", None), {"vcodec": "avc1", "acodec": "mp4a"}]}
  tracks = list_audio_tracks(info)
  assert len(tracks) == 1
  assert tracks[0]["is_original"] is True


def test_no_formats_at_all_returns_single_implicit_track():
  tracks = list_audio_tracks({"formats": []})
  assert tracks == [{"code": None, "label": "piste originale", "is_original": True}]


def test_explicit_acont_signal_identifies_original_and_dubbed():
  info = {"formats": [
    _fmt("en", 10, "English - original (original)", "original"),
    _fmt("fr", None, "Français - dubbed", "dubbed"),
    _fmt("es", None, "Español - dubbed", "dubbed"),
  ]}
  tracks = {t["code"]: t for t in list_audio_tracks(info)}
  assert tracks["en"]["is_original"] is True
  assert tracks["fr"]["is_original"] is False
  assert tracks["es"]["is_original"] is False
  assert tracks["fr"]["label"] == "français"


def test_multiple_quality_variants_of_same_language_are_grouped_once():
  info = {"formats": [
    _fmt("en", 10, "English - original (original)", "original", acodec="opus"),
    _fmt("en", 10, "English original (default), low", "original", acodec="mp4a.40.5"),
    _fmt("fr", None, "French, low", "dubbed", acodec="mp4a.40.5"),
    _fmt("fr", None, "French, medium", "dubbed", acodec="mp4a.40.2"),
  ]}
  tracks = list_audio_tracks(info)
  assert len(tracks) == 2  # un groupe par langue, pas par variante de qualité


def test_language_preference_used_as_last_resort_without_other_signals():
  info = {"formats": [
    {"vcodec": "none", "acodec": "opus", "language": "en", "language_preference": 10, "format_note": None, "url": ""},
    {"vcodec": "none", "acodec": "opus", "language": "fr", "language_preference": -1, "format_note": None, "url": ""},
  ]}
  tracks = {t["code"]: t for t in list_audio_tracks(info)}
  assert tracks["en"]["is_original"] is True
  assert tracks["fr"]["is_original"] is False


def test_video_only_formats_are_ignored():
  info = {"formats": [
    _fmt("en", 10, "English - original (original)", "original"),
    {"vcodec": "avc1", "acodec": "none", "language": None},
  ]}
  tracks = list_audio_tracks(info)
  assert len(tracks) == 1
