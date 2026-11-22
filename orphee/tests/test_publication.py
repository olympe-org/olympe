"""Publication texts: limits (2,200-character description with hashtags and credits, 3 to 8 hashtags),
credits LAST, and the user's edits without touching the AI proposal (versions are kept).
Pure functions plus the API with a simulated store."""
import pytest
from fastapi.testclient import TestClient

from app import publication, publication_store
from app.auth import require_auth
from app.main import app
from app.montage import translations
from app.routers import publication as router
from app.services.clipper_contents import parse_contents_response
from app.services.prompts.clipper_moments import PROMPT_VERSION, build_prompt_v4

from test_clipper_contents import _solo, _wrap

CREDITS = [{"channel": "Zerator", "url": "https://youtu.be/x?t=3s"}]


# ── Composition ─────────────────────────────────────────────────────────────

def test_the_text_ends_with_the_credits_after_the_hashtags():
  composed = publication.compose("Un clutch fou.", ["valorant", "#clutch"], CREDITS, "fr")
  assert composed["text"] == "Un clutch fou.\n\n#valorant #clutch\n\nSource : Zerator — https://youtu.be/x?t=3s"
  assert composed["text"].endswith(composed["credits_text"]) and composed["truncated"] is False


def test_the_credit_label_follows_the_publication_language():
  assert publication.credits_text(CREDITS, "en").startswith("Source: Zerator")
  assert publication.credits_text(CREDITS, "es").startswith("Fuente: Zerator")
  assert publication.credits_text([{"channel": None, "url": "https://youtu.be/y"}], "fr") == "Source : https://youtu.be/y"
  assert publication.credits_text([{"channel": "", "url": ""}], "fr") == ""


def test_a_long_description_is_cut_cleanly_and_the_credits_always_survive():
  body = "Une phrase complète. " * 200
  composed = publication.compose(body, ["a", "b", "c"], CREDITS, "fr")
  assert composed["length"] <= 2200 and composed["truncated"] is True
  assert composed["text"].endswith("Source : Zerator — https://youtu.be/x?t=3s")
  assert composed["description"].endswith(".")                                    # cut at a sentence end
  words = publication.compose("mot " * 1000, [], CREDITS, "fr")["description"]
  assert words.endswith("…") and words.count("mot") > 100                         # no sentence: cut at a word, with an ellipsis


def test_fit_text_leaves_short_text_alone_and_handles_tiny_budgets():
  assert publication.fit_text("court", 100) == "court"
  assert publication.fit_text("abcdefghij", 1) == ""


# ── Validating an edit ───────────────────────────────────────────────────────

def test_a_valid_edit_is_cleaned():
  title, description, tags = publication.validate_edit("  Mon titre ", " Texte ", ["Clutch", "#CLUTCH", "valo"], CREDITS, "fr")
  assert (title, description, tags) == ("Mon titre", "Texte", ["#clutch", "#valo"])     # normalized and de-duplicated


@pytest.mark.parametrize("kwargs, path", [
  ({"title": "   "}, "title"),
  ({"title": "x" * 101}, "title"),
  ({"hashtags": ["deux mots"]}, "hashtags[0]"),
  ({"hashtags": ["#"]}, "hashtags[0]"),
  ({"hashtags": [f"t{i}" for i in range(9)]}, "hashtags"),
  ({"description": "x" * 2200}, "description"),                                    # plus credits: too long
])
def test_invalid_edits_report_their_field(kwargs, path):
  args = {"title": "Titre", "description": "Texte", "hashtags": ["a"], **kwargs}
  with pytest.raises(publication.PublicationValidationError) as exc:
    publication.validate_edit(args["title"], args["description"], args["hashtags"], CREDITS, "fr")
  assert path in [issue.path for issue in exc.value.issues] and exc.value.code == "PUBLICATION_INVALID"


def test_the_length_error_says_how_many_characters_to_remove():
  credit_len = len(publication.credits_text(CREDITS, "fr"))
  body = "x" * (2200 - credit_len - 2 + 5)                                         # 5 too many
  with pytest.raises(publication.PublicationValidationError) as exc:
    publication.validate_edit("T", body, [], CREDITS, "fr")
  assert "Retire 5 caractères" in exc.value.issues[0].message


def test_exactly_at_the_limit_is_accepted():
  credit_len = len(publication.credits_text(CREDITS, "fr"))
  publication.validate_edit("T", "x" * (2200 - credit_len - 2), [], CREDITS, "fr")


# ── Ce que l'IA propose ─────────────────────────────────────────────────────

def test_generated_description_and_hashtags_are_bounded():
  item = _solo(publish_description="Phrase. " * 600, publish_hashtags=[f"tag{i}" for i in range(12)])
  parsed = parse_contents_response(_wrap(item), 3600.0)[0]
  assert len(parsed["publish_description"]) <= publication.GENERATED_BODY_MAX
  assert len(parsed["publish_hashtags"]) == 8 and parsed["publish_hashtags"][0] == "#tag0"


def test_the_prompt_asks_for_a_long_description_and_3_to_8_hashtags_without_credits():
  prompt = build_prompt_v4("youtube", "Zerator", "Titre", 3600.0, output_language="anglais")
  assert "3 à 8 hashtags" in prompt and "1 500 caractères" in prompt and "NI crédit" in prompt
  assert "3 à 6 hashtags" not in prompt
  assert PROMPT_VERSION == "contents-v5"                                          # the substance of the prompt changed


# ── API (simulated store) ────────────────────────────────────────────────────

USER = {"id": "11111111-1111-1111-1111-111111111111", "username": "alice", "is_admin": False}
MOMENT = {"id": "22222222-2222-2222-2222-222222222222", "user_id": USER["id"], "channel_name": "Zerator",
          "url": "https://youtu.be/x", "source_webpage_url": "https://www.youtube.com/watch?v=x"}
PROPOSAL = {"title": "Titre IA", "hook": "Hook", "description": "Description IA.", "hashtags": ["#ia", "#clip", "#valo"]}


@pytest.fixture
def api(monkeypatch):
  versions: list[dict] = []

  async def get_current(moment_id, language):
    mine = [v for v in versions if v["language"] == (language or "")]
    return mine[-1] if mine and not mine[-1]["reverted"] else None

  async def save(moment_id, user_id, language, title, description, hashtags):
    row = {"language": language or "", "title": title, "description": description, "hashtags": hashtags, "reverted": False,
           "created_at": "2026-11-22T10:00:00Z"}
    versions.append(row)
    return row

  async def revert(moment_id, user_id, language):
    if await get_current(moment_id, language) is None:
      return False
    versions.append({"language": language or "", "reverted": True, "hashtags": [], "title": None, "description": None})
    return True

  async def owned(moment_id, user):
    if moment_id != MOMENT["id"]:
      from app.services.clipper_errors import ClipperError
      raise ClipperError("SOURCE_UNAVAILABLE", "introuvable")
    return MOMENT

  async def proposed(moment, language):
    return dict(PROPOSAL, hashtags=list(PROPOSAL["hashtags"]))

  monkeypatch.setattr(publication_store, "get_current", get_current)
  monkeypatch.setattr(publication_store, "save", save)
  monkeypatch.setattr(publication_store, "revert", revert)
  monkeypatch.setattr(router, "load_owned_moment", owned)
  monkeypatch.setattr(router, "proposed_texts_in", proposed)
  monkeypatch.setattr(translations, "proposed_texts_in", proposed)
  app.dependency_overrides[require_auth] = lambda: USER
  client = TestClient(app)
  client.versions = versions
  yield client
  app.dependency_overrides.clear()


URL = f"/clipper/moments/{MOMENT['id']}/publication"


def test_the_view_gives_the_proposal_and_the_ready_to_copy_text(api):
  body = api.get(URL, params={"language": "en"}).json()
  assert body["original"] == body["current"] == {"title": "Titre IA", "description": "Description IA.", "hashtags": ["#ia", "#clip", "#valo"]}
  assert body["edited"] is False and body["language"] == "en"
  assert body["description_with_hashtags"] == "Description IA.\n\n#ia #clip #valo\n\nSource: Zerator — https://www.youtube.com/watch?v=x"
  assert body["limits"]["max_description_length"] == 2200 and body["truncated"] is False


def test_editing_keeps_the_original_and_marks_the_view_as_edited(api):
  body = api.put(URL, json={"language": "en", "title": "Mon titre", "hashtags": ["#a", "#b", "#c", "#d"]}).json()
  assert body["current"] == {"title": "Mon titre", "description": "Description IA.", "hashtags": ["#a", "#b", "#c", "#d"]}   # description not sent: kept
  assert body["original"]["title"] == "Titre IA" and body["original"]["hashtags"] == ["#ia", "#clip", "#valo"]            # proposition intacte
  assert body["edited"] is True
  assert api.get(URL, params={"language": "en"}).json()["current"]["title"] == "Mon titre"
  assert api.get(URL, params={"language": "fr"}).json()["edited"] is False                                                # another language is not touched


def test_every_save_adds_a_version_and_nothing_is_overwritten(api):
  api.put(URL, json={"title": "V1"})
  api.put(URL, json={"title": "V2"})
  assert [v["title"] for v in api.versions] == ["V1", "V2"]


def test_reverting_goes_back_to_the_proposal_but_keeps_the_history(api):
  api.put(URL, json={"title": "Mon titre"})
  body = api.delete(URL).json()
  assert body["edited"] is False and body["current"]["title"] == "Titre IA"
  assert len(api.versions) == 2 and api.versions[0]["title"] == "Mon titre"                                               # the edit stays in the history
  assert api.delete(URL).json()["edited"] is False and len(api.versions) == 2                                             # nothing to undo: nothing added


def test_invalid_edits_are_refused_with_field_paths(api):
  response = api.put(URL, json={"title": "", "hashtags": [f"t{i}" for i in range(9)]})
  assert response.status_code == 422
  detail = response.json()["detail"]
  assert detail["code"] == "PUBLICATION_INVALID" and {e["path"] for e in detail["errors"]} == {"title", "hashtags"}
  assert api.versions == []


def test_a_description_over_the_limit_is_refused(api):
  response = api.put(URL, json={"description": "x" * 2200})
  assert response.status_code == 422 and "Retire" in response.json()["detail"]["errors"][0]["message"]


def test_unknown_fields_and_bad_languages_are_refused(api):
  assert api.put(URL, json={"hook": "x"}).status_code == 422
  assert api.put(URL, json={"language": "français!!"}).status_code == 422


def test_someone_elses_or_unknown_moment_is_a_404(api, monkeypatch):
  assert api.get("/clipper/moments/33333333-3333-3333-3333-333333333333/publication").status_code == 404
  monkeypatch.setitem(MOMENT, "user_id", "99999999-9999-9999-9999-999999999999")
  assert api.put(URL, json={"title": "x"}).status_code == 404                     # reading is allowed (admin), writing never for someone else


def test_the_published_title_never_changes_the_title_shown_on_the_video(monkeypatch):
  """`{{title}}` (the scene variable) reads the proposal alone: `edited=False`."""
  import inspect
  from app.montage import source_prep
  assert "edited=False" in inspect.getsource(source_prep._prepared)
