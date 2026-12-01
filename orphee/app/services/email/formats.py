"""French formatting of the values shown in e-mails."""
from datetime import datetime, timezone

TITLE_IN_TABLE_CHARS = 40
ERROR_CHARS = 200


def plural(count: float, one: str, many: str) -> str:
  """The wording that agrees with `count` (in French, anything below 2 is singular)."""
  return one if count < 2 else many


def number(value: float, decimals: int = 0) -> str:
  return f"{value:.{decimals}f}".replace(".", ",")


def whole_or(value: float, decimals: int) -> str:
  """No decimals for a whole value, else `decimals` of them."""
  return number(value, 0 if float(value).is_integer() else decimals)


def duration(seconds: int) -> str:
  """45s, 3m, 3m 05s, 1h, 1h 04m."""
  if seconds < 60:
    return f"{seconds}s"
  if seconds < 3600:
    minutes, rest = divmod(seconds, 60)
    return f"{minutes}m {rest:02d}s" if rest else f"{minutes}m"
  hours, minutes = divmod(seconds // 60, 60)
  return f"{hours}h {minutes:02d}m" if minutes else f"{hours}h"


def size(size_bytes: int | None) -> str:
  """Empty when the size is unknown."""
  if not size_bytes:
    return ""
  if size_bytes < 1024:
    return f"{size_bytes} o"
  if size_bytes < 1024 ** 2:
    return f"{number(size_bytes / 1024)} Ko"
  if size_bytes < 1024 ** 3:
    return f"{number(size_bytes / 1024 ** 2)} Mo"
  return f"{number(size_bytes / 1024 ** 3, 2)} Go"


def day(value: datetime) -> str:
  return value.astimezone(timezone.utc).strftime("%d/%m/%Y")


def delay(minutes: int) -> str:
  """The lifetime of a link: whole hours from two hours up, else minutes."""
  if minutes >= 120 and minutes % 60 == 0:
    return f"{minutes // 60} heures"
  return f"{minutes} {plural(minutes, 'minute', 'minutes')}"


def shorten(title: str, limit: int = TITLE_IN_TABLE_CHARS) -> str:
  """A title cut to about `limit` characters, between two words when one ends late enough."""
  if len(title) <= limit:
    return title
  head = title[:limit]
  space = head.rfind(" ")
  return (head[:space] if space >= limit // 2 else head).rstrip() + "…"


def excerpt(error: str, limit: int = ERROR_CHARS) -> str:
  return error[:limit] + "…" if len(error) > limit else error


def reference(prefix: str, identifier) -> str | None:
  """The short reference of a footer (`dl_8f3a21c0`): the start of the identifier."""
  return f"{prefix}_{str(identifier).replace('-', '')[:8]}" if identifier else None
