import urllib.parse

# Detected from the domain, not yt-dlp's extractor: whether the proxy applies must be known BEFORE
# calling yt-dlp.
_DOMAIN_PLATFORMS = {
  "youtube.com":  "youtube",
  "youtu.be":     "youtube",
  "twitch.tv":    "twitch",
  "tiktok.com":   "tiktok",
  "instagram.com": "instagram",
}

# The sites a link may come from (safe_links.check_link): nothing else is ever read.
PLATFORM_DOMAINS = tuple(_DOMAIN_PLATFORMS)

# Query parameters kept per platform; everything else (tracking) is dropped from the normalised URL.
_KEPT_QUERY_PARAMS = {
  "youtube": {"v"},
}


def detect_platform(url: str) -> str:
  host = urllib.parse.urlparse(url).hostname or ""
  host = host.lower().removeprefix("www.").removeprefix("m.")
  for domain, platform in _DOMAIN_PLATFORMS.items():
    if host == domain or host.endswith(f".{domain}"):
      return platform
  return "unknown"


def normalize_url(url: str) -> str:
  """Removes tracking parameters from a URL."""
  parsed = urllib.parse.urlparse(url)
  platform = detect_platform(url)
  kept_keys = _KEPT_QUERY_PARAMS.get(platform, set())

  query_pairs = urllib.parse.parse_qsl(parsed.query)
  filtered = [(k, v) for k, v in query_pairs if k in kept_keys]

  return urllib.parse.urlunparse(parsed._replace(
    query=urllib.parse.urlencode(filtered),
    fragment="",
  ))


def timestamped_link(url: str, platform: str, seconds: float) -> str | None:
  """Link to the source at the right moment, only where the platform supports it; None otherwise
  rather than a link that would not jump there."""
  total = max(0, int(seconds))
  parsed = urllib.parse.urlparse(url)

  if platform == "youtube":
    query = dict(urllib.parse.parse_qsl(parsed.query))
    query["t"] = f"{total}s"
    return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query)))

  if platform == "twitch":
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    query = dict(urllib.parse.parse_qsl(parsed.query))
    query["t"] = f"{h}h{m}m{s}s"
    return urllib.parse.urlunparse(parsed._replace(query=urllib.parse.urlencode(query)))

  return None
