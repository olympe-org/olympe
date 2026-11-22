"""Pure helpers of the YouTube search: query normalization, pasted-link detection, turning a
yt-dlp entry into the item the front shows, and pagination arithmetic. No I/O."""
import re
import unicodedata
from datetime import datetime, timezone
from typing import Optional

_LINK_RE = re.compile(r"^(https?://\S+|(www\.|m\.)?(youtube\.com|youtu\.be|twitch\.tv|tiktok\.com)/\S*)$", re.IGNORECASE)
_WATCH_URL = "https://www.youtube.com/watch?v={id}"
_THUMBNAIL_URL = "https://i.ytimg.com/vi/{id}/hqdefault.jpg"


def normalize_query(query: str) -> str:
  """The cache key: Unicode-normalized, lower-cased, single-spaced."""
  return " ".join(unicodedata.normalize("NFKC", query).casefold().split())


def link_of(query: str) -> Optional[str]:
  """The URL when `query` is a pasted link (`https://...`, or a YouTube / Twitch / TikTok domain
  without scheme), else None."""
  text = query.strip()
  if not _LINK_RE.match(text):
    return None
  return text if text.lower().startswith("http") else f"https://{text}"


def published_at(entry: dict) -> Optional[str]:
  """The publication date (YYYY-MM-DD) when yt-dlp gives one.

  YouTube's flat listing often omits it: None rather than an invented date."""
  raw = entry.get("upload_date")
  if isinstance(raw, str) and re.fullmatch(r"\d{8}", raw):
    return f"{raw[:4]}-{raw[4:6]}-{raw[6:]}"
  timestamp = entry.get("timestamp") or entry.get("release_timestamp")
  if isinstance(timestamp, (int, float)) and timestamp > 0:
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).date().isoformat()
  return None


def _thumbnail(entry: dict, video_id: Optional[str]) -> Optional[str]:
  thumbnails = [t for t in (entry.get("thumbnails") or []) if t.get("url")]
  if thumbnails:
    return max(thumbnails, key=lambda t: t.get("width") or 0)["url"]
  if entry.get("thumbnail"):
    return entry["thumbnail"]
  return _THUMBNAIL_URL.format(id=video_id) if video_id else None


def entry_to_item(entry: dict) -> dict:
  """One search result, in a stable shape for the front."""
  video_id = entry.get("id")
  duration = entry.get("duration")
  views = entry.get("view_count")
  return {
    "id": video_id,
    "title": entry.get("title"),
    "channel": entry.get("channel") or entry.get("uploader"),
    "duration_seconds": int(duration) if isinstance(duration, (int, float)) else None,
    "view_count": int(views) if isinstance(views, (int, float)) else None,
    "published_at": published_at(entry),
    "thumbnail_url": _thumbnail(entry, video_id),
    "url": entry.get("webpage_url") or entry.get("url") or (_WATCH_URL.format(id=video_id) if video_id else None),
    "platform": "youtube",
  }


def page_slice(results: list[dict], page: int, page_size: int) -> tuple[list[dict], bool]:
  """The results of the requested page, and whether there are more beyond it."""
  start, end = (page - 1) * page_size, page * page_size
  return results[start:end], len(results) > end


def covers(results: list[dict], exhausted: bool, page: int, page_size: int, max_results: int) -> bool:
  """Can the cache answer this page, and say whether a next one exists?

  Yes when it holds something past the page, when YouTube has nothing more to give, or when the
  maximum number of results is already there."""
  return len(results) > page * page_size or exhausted or len(results) >= max_results
