"""A user's edits to a content's publication texts (orphee_clipper_moment_publication, migration 83).

Edits are versioned: every save adds a row, and the latest one for (content, language) counts.
`reverted` goes back to the AI proposal without erasing anything. The original proposal
(orphee_clipper_moments, cached translations) is never touched."""
from typing import Optional

from . import pg


async def get_current(moment_id: str, language: str) -> Optional[dict]:
  """The edit in force for (content, language); None if there is none or the latest version is a revert."""
  row = await pg.fetch_one(
    "SELECT * FROM orphee_clipper_moment_publication WHERE moment_id = %s AND language = %s "
    "ORDER BY created_at DESC LIMIT 1", (moment_id, language or ""))
  return None if row is None or row["reverted"] else row


async def save(moment_id: str, user_id: str, language: str, title: str, description: str, hashtags: list[str]) -> dict:
  return await pg.fetch_one(
    "INSERT INTO orphee_clipper_moment_publication (moment_id, user_id, language, title, description, hashtags) "
    "VALUES (%s, %s, %s, %s, %s, %s) RETURNING *", (moment_id, user_id, language or "", title, description, hashtags))


async def revert(moment_id: str, user_id: str, language: str) -> bool:
  """Go back to the AI proposal by adding a `reverted` version; False if there was nothing to undo."""
  if await get_current(moment_id, language) is None:
    return False
  await pg.fetch_one(
    "INSERT INTO orphee_clipper_moment_publication (moment_id, user_id, language, hashtags, reverted) "
    "VALUES (%s, %s, %s, '{}', true)", (moment_id, user_id, language or ""))
  return True
