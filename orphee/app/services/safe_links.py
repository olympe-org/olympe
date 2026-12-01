"""The ONLY gate for a link that comes from a person, before any program that reads it (yt-dlp).

Why: the text used to be handed to yt-dlp as is. A text starting with "--" was then an OPTION of the
command (confirmed with --version), and any address — the server's own included — was fetched.

A link is accepted when it is a plain http(s) address of a supported site. Nothing else: no other
scheme, no "user@host", no unusual port, no space or control character, no backslash (programs do not
all read those the same way), no look-alike host."""
import re
import urllib.parse

from .platform import PLATFORM_DOMAINS

MAX_LINK_LENGTH = 2048
_HOST = re.compile(r"[a-z0-9-]+(\.[a-z0-9-]+)+")


class UnsupportedLink(RuntimeError):
  """A RuntimeError like yt-dlp's own failures, whose text is read as "unsupported url" by the
  error mapping (clipper_errors), so people get the "link not supported" message."""

  def __init__(self, reason: str):
    super().__init__(f"Unsupported URL: lien refusé ({reason})")


def check_link(value: str) -> str:
  """The link to use (a missing "https://" is added), or UnsupportedLink."""
  url = (value or "").strip()
  if not url or len(url) > MAX_LINK_LENGTH:
    raise UnsupportedLink("vide ou trop long")
  if any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url:
    raise UnsupportedLink("caractère interdit")
  if "://" not in url:                       # pasted without it: "youtube.com/watch?v=…"
    url = "https://" + url
  try:
    parts = urllib.parse.urlsplit(url)
    port = parts.port
  except ValueError:
    raise UnsupportedLink("adresse illisible") from None
  if parts.scheme.lower() not in ("http", "https"):
    raise UnsupportedLink("protocole")
  if "@" in parts.netloc or port not in (None, 80, 443):
    raise UnsupportedLink("identifiant ou port")
  host = parts.hostname or ""
  if not _HOST.fullmatch(host) or not any(host == d or host.endswith("." + d) for d in PLATFORM_DOMAINS):
    raise UnsupportedLink("site non pris en charge")
  return url
