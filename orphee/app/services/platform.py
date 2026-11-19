import urllib.parse

# Détection par domaine, pas par extractor_key yt-dlp : on doit savoir si le
# proxy résidentiel s'applique AVANT d'appeler yt-dlp (get_source_info en a
# besoin pour son propre appel), donc pas de dépendance circulaire possible.
_DOMAIN_PLATFORMS = {
  "youtube.com":  "youtube",
  "youtu.be":     "youtube",
  "twitch.tv":    "twitch",
  "tiktok.com":   "tiktok",
  "instagram.com": "instagram",
}

# Paramètres de requête à garder par plateforme — tout le reste (tracking :
# si, utm_*, feature, igshid...) est retiré de l'URL normalisée.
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
  """Retire les paramètres de tracking d'une URL, garde le strict nécessaire."""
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
  """Lien direct vers la source au bon moment, seulement quand la plateforme
  le permet (historique clipper) — TikTok/Instagram n'ont pas d'équivalent
  fiable, on retourne None plutôt qu'un lien qui ne sautera pas au bon endroit."""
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
