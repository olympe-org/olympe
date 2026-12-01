"""Publication texts of a clip content: title, description and hashtags in the chosen publication
language, editable by the user WITHOUT touching the AI proposal (both are kept, so "go back to the
proposal" works). See orphee/docs/projects.md ("Textes de publication")."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .. import publication, publication_store
from ..auth import require_auth
from ..http_errors import http_error
from ..montage.moments import load_owned_moment
from ..montage.translations import moment_texts_in, proposed_texts_in
from ..services.clipper_errors import ClipperError
from ..services.languages import LANGUAGE_CODE_PATTERN

router = APIRouter()


class PublicationBody(BaseModel):
  """Only the fields sent are changed; the others keep their current value."""
  model_config = ConfigDict(extra="forbid")

  language: Optional[str] = Field(None, pattern=LANGUAGE_CODE_PATTERN,
                                  description="Publication language (the subtitles'); missing = the original language")
  title: Optional[str] = None
  description: Optional[str] = None
  hashtags: Optional[list[str]] = None


LANGUAGE_QUERY = Query(None, pattern=LANGUAGE_CODE_PATTERN)


async def _owned_moment(moment_id: str, user: dict, owner_only: bool = False) -> dict:
  """The caller's content, or a 404 (administrators included; `owner_only` is now always true)."""
  try:
    moment = await load_owned_moment(moment_id, user)
  except ClipperError:
    raise HTTPException(status_code=404, detail="Contenu introuvable.")
  if owner_only and str(moment["user_id"]) != str(user["id"]):
    raise HTTPException(status_code=404, detail="Contenu introuvable.")
  return moment


def _credits(moment: dict) -> list[dict]:
  return [{"channel": moment.get("channel_name") or "", "url": moment.get("source_webpage_url") or moment.get("url")}]


def _fields(texts: dict) -> dict:
  return {"title": texts["title"], "description": texts["description"], "hashtags": list(texts["hashtags"])}


async def _view(moment: dict, language: Optional[str]) -> dict:
  proposal = await proposed_texts_in(moment, language)
  current = await moment_texts_in(moment, language)
  edit = await publication_store.get_current(str(moment["id"]), language or "")
  credits = _credits(moment)
  composed = publication.compose(current["description"], current["hashtags"], credits, language)
  return {
    "moment_id": str(moment["id"]),
    "language": language,
    "original": _fields(proposal),  # the AI proposal: never modified
    "current": _fields(current),  # what will be published
    "edited": edit is not None,
    "edited_at": edit["created_at"] if edit else None,
    "credits": credits,
    "credits_text": composed["credits_text"],
    "description_with_hashtags": composed["text"],  # ready to copy: description, hashtags, credits last
    "length": composed["length"],
    "truncated": composed["truncated"],
    "limits": publication.limits(),
  }


@router.get("/moments/{moment_id}/publication")
async def get_publication(moment_id: str, language: Optional[str] = LANGUAGE_QUERY, user: dict = Depends(require_auth)):
  """The content's publication texts in `language`: `original` (AI proposal), `current` (the user's
  edit if any, else the proposal), `edited`, the source credits and the ready-to-copy text
  (description, hashtags, credits last; 2,200 characters at most).

  A language different from the audio's triggers a translation, cached afterwards."""
  return await _view(await _owned_moment(moment_id, user), language)


@router.put("/moments/{moment_id}/publication")
async def put_publication(moment_id: str, body: PublicationBody, user: dict = Depends(require_auth)):
  """Edit title, description and/or hashtags (only the fields sent). The AI proposal stays intact and
  every version is kept.

  `422 PUBLICATION_INVALID` (`errors: [{path, message}]`): empty or over-100-character title, more
  than 8 hashtags, or a full text over 2,200 characters."""
  moment = await _owned_moment(moment_id, user, owner_only=True)
  language = body.language
  current = await moment_texts_in(moment, language)
  sent = body.model_fields_set

  try:
    title, description, hashtags = publication.validate_edit(
      body.title if "title" in sent else current["title"],
      body.description if "description" in sent else current["description"],
      body.hashtags if "hashtags" in sent else current["hashtags"],
      _credits(moment), language)
  except ClipperError as e:
    raise http_error(e)

  await publication_store.save(str(moment["id"]), str(user["id"]), language or "", title, description, hashtags)
  return await _view(moment, language)


@router.delete("/moments/{moment_id}/publication")
async def revert_publication(moment_id: str, language: Optional[str] = LANGUAGE_QUERY, user: dict = Depends(require_auth)):
  """Go back to the AI proposal (the edited version stays in the history)."""
  moment = await _owned_moment(moment_id, user, owner_only=True)
  await publication_store.revert(str(moment["id"]), str(user["id"]), language or "")
  return await _view(moment, language)
