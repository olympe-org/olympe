from app.services.platform import detect_platform, normalize_url


def test_detect_platform_youtube_variants():
  assert detect_platform("https://www.youtube.com/watch?v=abc") == "youtube"
  assert detect_platform("https://youtu.be/abc") == "youtube"
  assert detect_platform("https://m.youtube.com/watch?v=abc") == "youtube"


def test_detect_platform_others():
  assert detect_platform("https://www.twitch.tv/some_channel/clip/abc") == "twitch"
  assert detect_platform("https://www.tiktok.com/@user/video/123") == "tiktok"
  assert detect_platform("https://www.instagram.com/reel/abc/") == "instagram"


def test_detect_platform_unknown():
  assert detect_platform("https://example.com/video") == "unknown"


def test_normalize_url_strips_tracking_params_but_keeps_video_id():
  url = "https://www.youtube.com/watch?v=abc123&si=someTrackingId&feature=share"
  normalized = normalize_url(url)
  assert "v=abc123" in normalized
  assert "si=" not in normalized
  assert "feature=" not in normalized


def test_normalize_url_strips_fragment():
  url = "https://www.tiktok.com/@user/video/123#comments"
  assert "#" not in normalize_url(url)


def test_normalize_url_strips_all_query_params_for_non_youtube():
  url = "https://www.instagram.com/reel/abc/?igshid=xyz"
  assert "igshid" not in normalize_url(url)
