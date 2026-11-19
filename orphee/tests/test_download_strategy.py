import pytest

from app.services.download_strategy import (
  SECTION_THROTTLE_MULTIPLIER,
  WHOLE_DOWNLOAD_OVERHEAD_SECONDS,
  estimate_format_bitrate_bps,
  pick_probe_url,
  should_download_whole,
)

MAX_ANALYSIS = 3600.0


def _video_fmt(height, tbr, url="https://example.com/v"):
  return {"vcodec": "avc1", "acodec": "none", "height": height, "tbr": tbr, "url": url, "protocol": "https"}


def _audio_fmt(language, abr, url="https://example.com/a"):
  return {"vcodec": "none", "acodec": "opus", "language": language, "abr": abr, "url": url, "protocol": "https"}


# ── estimate_format_bitrate_bps ─────────────────────────────────────────────

def test_estimate_bitrate_picks_highest_720p_video_and_matching_audio():
  info = {"formats": [
    _video_fmt(360, 500), _video_fmt(720, 2000), _video_fmt(1080, 5000),  # 1080p ignoré (> 720)
    _audio_fmt("en", 128), _audio_fmt("fr", 96),
  ]}
  bps = estimate_format_bitrate_bps(info, "fr")
  assert bps == (2000 + 96) * 1000 / 8


def test_estimate_bitrate_falls_back_to_any_audio_if_language_not_found():
  info = {"formats": [_video_fmt(720, 2000), _audio_fmt("en", 128)]}
  bps = estimate_format_bitrate_bps(info, "de")
  assert bps == (2000 + 128) * 1000 / 8


def test_estimate_bitrate_none_without_video_candidates():
  info = {"formats": [_audio_fmt("en", 128)]}
  assert estimate_format_bitrate_bps(info, None) is None


def test_estimate_bitrate_none_without_audio_candidates():
  info = {"formats": [_video_fmt(720, 2000)]}
  assert estimate_format_bitrate_bps(info, None) is None


def test_estimate_bitrate_empty_formats():
  assert estimate_format_bitrate_bps({"formats": []}, None) is None


def test_estimate_bitrate_ignores_hls_manifest_formats():
  # Un format HLS (m3u8_native) annonce un tbr plus élevé que le vrai flux
  # https, mais son `url` pointe vers une playlist texte, pas des octets
  # vidéo — doit être ignoré même s'il a le plus gros chiffre. Bug réel
  # rencontré en conversation (itag 232 vs itag 398 sur une vraie vidéo).
  info = {"formats": [
    {"vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 2566.0, "protocol": "m3u8_native", "url": "manifest"},
    {"vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 849.0, "protocol": "https", "url": "real"},
    _audio_fmt("en", 128),
  ]}
  bps = estimate_format_bitrate_bps(info, None)
  assert bps == (849.0 + 128) * 1000 / 8


# ── pick_probe_url ───────────────────────────────────────────────────────────

def test_pick_probe_url_returns_highest_bitrate_720p_video():
  info = {"formats": [
    _video_fmt(360, 500, url="low"), _video_fmt(720, 2000, url="high"), _video_fmt(1080, 9000, url="too-big"),
  ]}
  assert pick_probe_url(info) == "high"


def test_pick_probe_url_none_without_candidates():
  assert pick_probe_url({"formats": [_audio_fmt("en", 128)]}) is None


def test_pick_probe_url_ignores_hls_manifest_even_with_higher_bitrate():
  info = {"formats": [
    {"vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 2566.0, "protocol": "m3u8_native", "url": "manifest"},
    {"vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 849.0, "protocol": "https", "url": "real"},
  ]}
  assert pick_probe_url(info) == "real"


# ── should_download_whole ───────────────────────────────────────────────────

def test_hard_cap_blocks_videos_longer_than_max_analysis():
  # Même avec des mesures très favorables, jamais au-delà du plafond.
  assert should_download_whole(4000, 60, 1_000_000, 100_000_000, MAX_ANALYSIS) is False


def test_unknown_duration_is_rejected():
  assert should_download_whole(None, 60, 1_000_000, 10_000_000, MAX_ANALYSIS) is False


def test_missing_bitrate_estimate_defaults_to_false():
  assert should_download_whole(600, 60, None, 10_000_000, MAX_ANALYSIS) is False


def test_missing_throughput_measurement_defaults_to_false():
  assert should_download_whole(600, 60, 500_000, None, MAX_ANALYSIS) is False


def test_clear_win_short_video_small_clip_fast_connection():
  # Vidéo de 34 min, débit ~260 Ko/s estimé, connexion mesurée à 40 Mo/s —
  # reproduit le cas réel testé en conversation.
  duration = 2037.0
  bitrate_bps = 260_000
  throughput_bps = 40_000_000
  assert should_download_whole(duration, 180.0, bitrate_bps, throughput_bps, MAX_ANALYSIS) is True


def test_clear_loss_tiny_clip_on_long_video_slow_connection():
  # 10s demandées sur une vidéo de 55 min, connexion mesurée lente (comme un
  # proxy résidentiel chargé) — télécharger le tout ne doit pas valoir le coup.
  duration = 3300.0
  bitrate_bps = 260_000
  throughput_bps = 300_000  # à peine plus vite que le débit du flux lui-même
  assert should_download_whole(duration, 10.0, bitrate_bps, throughput_bps, MAX_ANALYSIS) is False


def test_decision_boundary_matches_manual_time_computation():
  duration, bitrate_bps, throughput_bps = 1000.0, 200_000, 5_000_000
  requested = 50.0
  time_whole = (bitrate_bps * duration) / throughput_bps + WHOLE_DOWNLOAD_OVERHEAD_SECONDS
  time_section = requested / SECTION_THROTTLE_MULTIPLIER
  expected = time_whole < time_section
  assert should_download_whole(duration, requested, bitrate_bps, throughput_bps, MAX_ANALYSIS) == expected
