"""YouTube search: normalization, pasted links, results, cache and pagination, the per-user limit, the Pi
being offline (no burst of failures, expired fallback) and admin settings. The cache and the log are
simulated in memory; yt-dlp is never launched."""
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import admin_settings, config, task_queue, youtube_search
from app.auth import require_auth
from app.main import app
from app.services import yt_dlp
from app.services.clipper_errors import ClipperError

USER = {"id": "11111111-1111-1111-1111-111111111111", "username": "alice", "is_admin": False}


def _entry(i: int, **extra) -> dict:
  return {"id": f"vid{i:03d}", "title": f"Titre {i}", "channel": "Zerator", "duration": 600 + i, "view_count": 1000 * i, **extra}


# ── Pur ─────────────────────────────────────────────────────────────────────

def test_the_cache_key_ignores_case_width_and_spaces():
  assert youtube_search.normalize_query("  Valorant   CLUTCH ") == "valorant clutch"
  assert youtube_search.normalize_query("ＶＡＬＯ  rant") == "valo rant"          # plein chasse -> normal


@pytest.mark.parametrize("text, expected", [
  ("https://www.youtube.com/watch?v=abc", "https://www.youtube.com/watch?v=abc"),
  ("youtu.be/abc", "https://youtu.be/abc"),
  ("www.twitch.tv/videos/123", "https://www.twitch.tv/videos/123"),
  ("tiktok.com/@x/video/1", "https://tiktok.com/@x/video/1"),
  ("https://example.com/x", "https://example.com/x"),                            # it is a link, refused further on
  ("valorant clutch youtube.com", None),
  ("comment faire un clutch", None),
])
def test_link_detection(text, expected):
  assert youtube_search.link_of(text) == expected


def test_entry_is_turned_into_a_stable_item():
  item = youtube_search.entry_to_item(_entry(1, upload_date="20260315", thumbnails=[{"url": "s.jpg", "width": 100}, {"url": "big.jpg", "width": 480}]))
  assert item == {
    "id": "vid001", "title": "Titre 1", "channel": "Zerator", "duration_seconds": 601, "view_count": 1000,
    "published_at": "2026-03-15", "thumbnail_url": "big.jpg", "url": "https://www.youtube.com/watch?v=vid001", "platform": "youtube",
  }


def test_missing_fields_stay_null_instead_of_being_invented():
  item = youtube_search.entry_to_item({"id": "abc", "title": "T"})
  assert item["published_at"] is None and item["view_count"] is None and item["duration_seconds"] is None
  assert item["thumbnail_url"] == "https://i.ytimg.com/vi/abc/hqdefault.jpg"       # falls back to the standard thumbnail
  assert youtube_search.published_at({"timestamp": 1773532800}) == "2026-03-15"


def test_page_slicing_and_what_the_cache_can_serve():
  results = [{"id": str(i)} for i in range(11)]
  page, more = youtube_search.page_slice(results, 1, 10)
  assert len(page) == 10 and more is True
  page, more = youtube_search.page_slice(results, 2, 10)
  assert [r["id"] for r in page] == ["10"] and more is False
  assert youtube_search.covers(results, False, 1, 10, 50) is True               # 11 > 10: we know there is a next page
  assert youtube_search.covers(results[:10], False, 1, 10, 50) is False         # exactly 10: we cannot tell, a search is needed
  assert youtube_search.covers(results[:10], True, 1, 10, 50) is True           # YouTube has nothing more
  assert youtube_search.covers(results[:10], False, 5, 10, 50) is False


# ── Simulating the database, yt-dlp and the Pi ───────────────────────────────

@pytest.fixture
def world(monkeypatch):
  state = {
    "cache": {}, "log": [], "calls": [], "fail": None, "total": 40, "ttl_hours": 24.0, "limit": 30,
    "breaker": None, "outcomes": [], "now": datetime.now(timezone.utc),
  }
  monkeypatch.setattr(youtube_search, "_cooldown_until", 0.0)
  monkeypatch.setattr(youtube_search, "_locks", {})
  monkeypatch.setenv("YTDLP_PROXY", "socks5://pi:1080")

  async def search_entries(query, count, timeout):
    state["calls"].append((query, count))
    if state["fail"]:
      raise RuntimeError(state["fail"])
    return [_entry(i) for i in range(min(count, state["total"]))]

  async def cache_row(key):
    return state["cache"].get(key)

  async def cache_store(key, query, results, exhausted):
    state["cache"][key] = {"results": results, "exhausted": exhausted, "fetched_at": datetime.now(timezone.utc)}

  async def get_effective(key, fallback):
    return {"youtube_search_cache_ttl_hours": state["ttl_hours"], "youtube_search_user_limit_per_hour": state["limit"]}[key]

  async def fetch_one(query, params=()):
    if "count(*)" in query:
      mine = [t for t in state["log"] if t > datetime.now(timezone.utc) - timedelta(hours=1)]
      return {"n": len(mine), "oldest": min(mine) if mine else None}
    state["log"].append(datetime.now(timezone.utc))

  async def breaker_state(resource):
    return state["breaker"]

  async def record(apply_proxy, ok, message=None):
    state["outcomes"].append((apply_proxy, ok, message))

  monkeypatch.setattr(yt_dlp, "search_entries", search_entries)
  monkeypatch.setattr(youtube_search, "_cache_row", cache_row)
  monkeypatch.setattr(youtube_search, "_cache_store", cache_store)
  monkeypatch.setattr(admin_settings, "get_effective", get_effective)
  monkeypatch.setattr(youtube_search.pg, "fetch_one", fetch_one)
  monkeypatch.setattr(task_queue, "get_circuit_breaker_state", breaker_state)
  monkeypatch.setattr(youtube_search, "record_pi_download_outcome", record)
  return state


# ── Recherche, cache, pagination ────────────────────────────────────────────

async def test_first_search_runs_yt_dlp_once_and_caches_the_results(world):
  first = await youtube_search.search(USER, "Valorant clutch")
  assert [i["id"] for i in first["items"]][:2] == ["vid000", "vid001"] and len(first["items"]) == 10
  assert first["cached"] is False and first["has_more"] is True and first["mode"] == "search"
  assert world["calls"] == [("Valorant clutch", 11)]                              # 10 + 1 to know whether there is a next page
  again = await youtube_search.search(USER, "  valorant   CLUTCH ")              # the same normalized query
  assert again["cached"] is True and world["calls"] == [("Valorant clutch", 11)]


async def test_see_more_only_fetches_what_is_missing_and_then_serves_from_the_cache(world):
  await youtube_search.search(USER, "clutch", page=1)
  second = await youtube_search.search(USER, "clutch", page=2)
  assert second["items"][0]["id"] == "vid010" and second["has_more"] is True
  assert world["calls"] == [("clutch", 11), ("clutch", 21)]
  await youtube_search.search(USER, "clutch", page=2)
  await youtube_search.search(USER, "clutch", page=1)
  assert len(world["calls"]) == 2                                                 # everything is cached now


async def test_the_last_page_says_there_is_nothing_more(world):
  world["total"] = 14
  last = await youtube_search.search(USER, "peu de résultats", page=2)
  assert [i["id"] for i in last["items"]] == ["vid010", "vid011", "vid012", "vid013"] and last["has_more"] is False
  beyond = await youtube_search.search(USER, "peu de résultats", page=3)
  assert beyond["items"] == [] and beyond["has_more"] is False


async def test_results_stop_at_the_configured_maximum(world, monkeypatch):
  monkeypatch.setattr(config, "YOUTUBE_SEARCH_MAX_RESULTS", 20)
  world["total"] = 500
  page2 = await youtube_search.search(USER, "énorme", page=2)
  assert page2["has_more"] is False and world["calls"][-1][1] == 20
  page3 = await youtube_search.search(USER, "énorme", page=3)
  assert page3["items"] == [] and len(world["calls"]) == 1                        # nothing more to look for


async def test_the_cache_lifetime_comes_from_the_admin_setting(world):
  await youtube_search.search(USER, "durée")
  world["cache"]["durée"]["fetched_at"] -= timedelta(hours=25)                    # plus vieux que 24 h
  await youtube_search.search(USER, "durée")
  assert len(world["calls"]) == 2
  world["ttl_hours"] = 72.0                                                       # the admin lengthens it: an age of 25 h is valid again
  world["cache"]["durée"]["fetched_at"] -= timedelta(hours=25)
  await youtube_search.search(USER, "durée")
  assert len(world["calls"]) == 2


# ── Limite par utilisateur ──────────────────────────────────────────────────

async def test_the_hourly_limit_counts_real_searches_not_cache_hits(world):
  world["limit"] = 2
  await youtube_search.search(USER, "a")
  await youtube_search.search(USER, "a")                                           # cache : ne compte pas
  await youtube_search.search(USER, "b")
  with pytest.raises(youtube_search.SearchError) as exc:
    await youtube_search.search(USER, "c")
  assert exc.value.code == "SEARCH_LIMIT_REACHED" and exc.value.retry_after_seconds > 0
  assert "colle directement le lien" in exc.value.action
  assert (await youtube_search.search(USER, "a"))["cached"] is True              # the cache is still served


async def test_admins_and_a_zero_limit_are_not_limited(world):
  world["limit"] = 1
  for q in ("x", "y", "z"):
    await youtube_search.search({**USER, "is_admin": True}, q)
  world["limit"] = 0
  for q in ("u", "v"):
    await youtube_search.search(USER, q)
  assert len(world["calls"]) == 5


# ── Pi hors ligne ───────────────────────────────────────────────────────────

async def test_a_connection_failure_returns_the_catalogue_error_then_stops_hammering_the_pi(world):
  world["fail"] = "yt-dlp search a échoué : Unable to connect to proxy: connection refused"
  with pytest.raises(youtube_search.SearchError) as exc:
    await youtube_search.search(USER, "panne")
  assert exc.value.code == "SEARCH_UNAVAILABLE" and "colle directement le lien" in exc.value.action
  assert world["outcomes"][-1][1] is False                                         # the shared circuit breaker is fed
  for _ in range(5):                                                               # the burst does not go back to yt-dlp
    with pytest.raises(youtube_search.SearchError):
      await youtube_search.search(USER, "panne")
  assert len(world["calls"]) == 1


async def test_an_open_breaker_answers_immediately_without_running_yt_dlp(world):
  world["breaker"] = {"state": "open", "opened_at": datetime.now(timezone.utc) - timedelta(seconds=100)}
  with pytest.raises(youtube_search.SearchError) as exc:
    await youtube_search.search(USER, "disjoncteur")
  assert exc.value.code == "SEARCH_UNAVAILABLE" and 400 < exc.value.retry_after_seconds <= 500
  assert world["calls"] == [] and world["log"] == []                               # nothing launched, nothing counted against the limit


async def test_a_half_open_breaker_lets_a_search_through_as_the_probe(world):
  world["breaker"] = {"state": "open", "opened_at": datetime.now(timezone.utc) - timedelta(seconds=config.PI_CIRCUIT_BREAKER_OPEN_SECONDS + 5)}
  assert (await youtube_search.search(USER, "sonde"))["cached"] is False


async def test_stale_results_are_served_as_a_fallback_when_the_pi_is_down(world):
  await youtube_search.search(USER, "secours")
  world["cache"]["secours"]["fetched_at"] -= timedelta(days=3)
  world["fail"] = "connection refused"
  page = await youtube_search.search(USER, "secours")
  assert page["stale"] is True and page["cached"] is True and len(page["items"]) == 10


async def test_non_connectivity_failures_do_not_start_the_cooldown(world):
  world["fail"] = "yt-dlp search a échoué : résultat illisible"
  for _ in range(2):
    with pytest.raises(youtube_search.SearchError):
      await youtube_search.search(USER, "bizarre")
  assert len(world["calls"]) == 2


# ── Pasted link ──────────────────────────────────────────────────────────────

@pytest.fixture
def link_info(monkeypatch):
  calls = []

  async def get_source_info(url, apply_proxy=True):
    calls.append((url, apply_proxy))
    return {"id": "abc", "title": "Ma vidéo", "duration": 4000, "thumbnail": "t.jpg", "is_live": False, "webpage_url": url,
            "channel_name": "Zerator", "view_count": 12, "upload_date": "20260101", "timestamp": None}

  monkeypatch.setattr(yt_dlp, "get_source_info", get_source_info)
  return calls


async def test_a_pasted_link_returns_the_video_metadata_without_searching(world, link_info):
  result = await youtube_search.search(USER, "https://www.youtube.com/watch?v=abc&utm_source=x")
  assert result["mode"] == "link" and result["has_more"] is False and len(result["items"]) == 1
  item = result["items"][0]
  assert item["title"] == "Ma vidéo" and item["channel"] == "Zerator" and item["platform"] == "youtube"
  assert item["duration_seconds"] == 4000 and item["published_at"] == "2026-01-01" and item["view_count"] == 12
  assert item["requires_range"] is True                                            # longer than the analysable duration
  assert link_info == [("https://www.youtube.com/watch?v=abc", True)]              # a cleaned link, through the proxy
  assert world["calls"] == [] and world["log"] == []                               # ni recherche ni limite


async def test_twitch_links_skip_the_proxy(world, link_info):
  await youtube_search.search(USER, "https://www.twitch.tv/videos/123")
  assert link_info == [("https://www.twitch.tv/videos/123", False)]


async def test_an_unsupported_site_is_refused_with_the_known_code(world, link_info):
  with pytest.raises(ClipperError) as exc:
    await youtube_search.search(USER, "https://example.com/video")
  assert exc.value.code == "SOURCE_UNSUPPORTED" and "YouTube, Twitch ou TikTok" in exc.value.action


async def test_a_private_video_maps_to_the_catalogue_error(world, monkeypatch):
  async def broken(url, apply_proxy=True):
    raise RuntimeError("yt-dlp a échoué à lire les infos de la vidéo : Private video")

  monkeypatch.setattr(yt_dlp, "get_source_info", broken)
  with pytest.raises(ClipperError) as exc:
    await youtube_search.search(USER, "https://www.youtube.com/watch?v=secret")
  assert exc.value.code == "SOURCE_PRIVATE"


# ── HTTP ────────────────────────────────────────────────────────────────────

@pytest.fixture
def api(world):
  app.dependency_overrides[require_auth] = lambda: USER
  yield TestClient(app)
  app.dependency_overrides.clear()


def test_search_endpoint_returns_a_page(api, world):
  body = api.get("/youtube/search", params={"q": "clutch", "page_size": 5}).json()
  assert len(body["items"]) == 5 and body["page_size"] == 5 and body["has_more"] is True and body["items"][0]["id"] == "vid000"


def test_limit_and_outage_have_their_status_codes_and_retry_after(api, world):
  world["limit"] = 1
  api.get("/youtube/search", params={"q": "un"})
  limited = api.get("/youtube/search", params={"q": "deux"})
  assert limited.status_code == 429 and limited.json()["detail"]["code"] == "SEARCH_LIMIT_REACHED"
  assert int(limited.headers["Retry-After"]) > 0
  world["limit"] = 30
  world["fail"] = "connection refused"
  down = api.get("/youtube/search", params={"q": "trois"})
  assert down.status_code == 503 and down.json()["detail"]["code"] == "SEARCH_UNAVAILABLE"


def test_invalid_parameters_are_refused(api):
  assert api.get("/youtube/search", params={"q": ""}).status_code == 422
  assert api.get("/youtube/search", params={"q": "x", "page": 0}).status_code == 422
  assert api.get("/youtube/search", params={"q": "x", "page_size": 99}).status_code == 422


def test_the_settings_are_registered_for_admins():
  from app.routers import admin_settings as router_mod
  assert router_mod._REGISTRY["youtube_search_cache_ttl_hours"][2] is True and router_mod._REGISTRY["youtube_search_cache_ttl_hours"][1] == 24.0
  router_mod._REGISTRY["youtube_search_user_limit_per_hour"][0](0)                  # 0 = unlimited
  with pytest.raises(ValueError):
    router_mod._REGISTRY["youtube_search_cache_ttl_hours"][0](0)
