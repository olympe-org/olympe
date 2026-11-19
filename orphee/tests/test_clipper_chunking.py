import asyncio

import pytest

from app.services import clipper_chunking, ffmpeg


def _seg(start, end):
  return {"start": start, "end": end, "start_visual": "sv", "end_visual": "ev"}


def _content(start, end, score=80, **overrides):
  base = {
    "format": "solo", "segments": [_seg(start, end)], "category": "funny",
    "display_title": "dt", "display_description": "dd",
    "publish_title": "pt", "publish_hook": "ph", "publish_description": "pd", "publish_hashtags": ["#a"],
    "score": score, "reason": "r", "monetizable": True,
  }
  base.update(overrides)
  return base


# ── compute_chunks ──────────────────────────────────────────────────────────

def test_duration_under_chunk_size_is_a_single_chunk():
  assert clipper_chunking.compute_chunks(300.0, 600.0, 180.0) == [(0.0, 300.0)]


def test_overlap_must_be_strictly_less_than_chunk_size():
  with pytest.raises(ValueError):
    clipper_chunking.compute_chunks(1200.0, 600.0, 600.0)


def test_chunks_overlap_by_the_configured_amount():
  chunks = clipper_chunking.compute_chunks(1200.0, 600.0, 180.0)
  # step = 600-180 = 420 ; tranches : [0,600], [420,1020], [840,1200]
  assert chunks == [(0.0, 600.0), (420.0, 1020.0), (840.0, 1200.0)]


def test_degenerate_trailing_chunk_is_absorbed_into_previous():
  # step=420 ; une 3e tranche démarrerait à 840 et durerait 1200-840=360,
  # ici la vidéo finit à 980 -> reste de 980-840=140s < overlap (180s) ->
  # absorbée dans la précédente plutôt qu'un appel Gemini pour presque rien.
  chunks = clipper_chunking.compute_chunks(980.0, 600.0, 180.0)
  assert chunks == [(0.0, 600.0), (420.0, 980.0)]


def test_exact_multiple_of_step_ends_cleanly():
  chunks = clipper_chunking.compute_chunks(600.0, 600.0, 180.0)
  assert chunks == [(0.0, 600.0)]


# ── detect_contents_chunked : offset + fusion + dédoublonnage ──────────────

async def test_segments_are_offset_by_their_chunk_start(monkeypatch, tmp_path):
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    chunk_context = kw["chunk_context"]
    chunk_start = chunk_context[0]
    # Un seul contenu par tranche, à 10s du début de CETTE tranche.
    return [_content(10.0, 20.0)], 10, 20, 0, f"raw-{chunk_start}"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  contents, total_in, total_out, total_think, chunk_results = await clipper_chunking.detect_contents_chunked(
    "s1", "lowres.mp4", str(tmp_path), "youtube", "chan", "title", total_duration=1200.0,
    chunk_seconds=600.0, overlap_seconds=180.0, concurrency=3,
  )

  starts = sorted(c["segments"][0]["start"] for c in contents)
  # Tranches à 0, 420, 840 (voir test compute_chunks ci-dessus) + 10s locales.
  assert starts == [10.0, 430.0, 850.0]
  assert total_in == 30  # 10 tokens * 3 tranches
  assert total_out == 60
  assert len(chunk_results) == 3
  assert {r["raw_text"] for r in chunk_results} == {"raw-0.0", "raw-420.0", "raw-840.0"}


async def test_same_moment_found_in_two_overlapping_chunks_is_deduped(monkeypatch, tmp_path):
  """Un moment dans la zone de chevauchement est souvent vu par les deux
  tranches voisines — doit rester UNIQUE après fusion, en gardant le
  meilleur score (brief qualité, analyse par tranches)."""
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    chunk_start, chunk_end, _total = kw["chunk_context"]
    if chunk_start == 0.0:
      # Vu à la fin de la 1ère tranche (absolu : 580-590), score 70.
      return [_content(580.0, 590.0, score=70)], 1, 1, 0, "raw-0"
    if chunk_start == 420.0:
      # Même moment, vu au début de la 2e tranche (absolu : 580-590, soit
      # 160-170 en local puisque cette tranche démarre à 420), score 90.
      return [_content(160.0, 170.0, score=90)], 1, 1, 0, "raw-420"
    return [], 0, 0, 0, "raw-other"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  contents, *_rest = await clipper_chunking.detect_contents_chunked(
    "s1", "lowres.mp4", str(tmp_path), "youtube", "chan", "title", total_duration=1200.0,
    chunk_seconds=600.0, overlap_seconds=180.0, concurrency=3,
  )

  assert len(contents) == 1
  assert contents[0]["score"] == 90  # le meilleur des deux a gagné
  assert contents[0]["segments"][0]["start"] == 580.0


# ── Persistance par tranche : reprise, garde-fou config, callbacks (brief
# phase A, résistance, suite, 2026-11-18, point 1) ──────────────────────────

def _cached_chunk(chunk_index, chunk_start, chunk_end, **overrides):
  base = {
    "id": f"run-{chunk_index}", "chunk_start_seconds": chunk_start, "chunk_end_seconds": chunk_end,
    "gemini_model": "gemini-x", "prompt_version": "contents-v4", "thinking_level": "MEDIUM",
    "audio_language": "fr", "contents_raw": [_content(10.0, 20.0)],
    "input_tokens": 5, "output_tokens": 6, "thinking_tokens": 7, "raw_text": "cached-raw",
  }
  base.update(overrides)
  return base


async def test_kill_after_2_of_4_chunks_resume_calls_only_the_missing_two(monkeypatch, tmp_path):
  """Simule exactement l'incident visé : un kill après que 2 tranches sur 4
  ont réussi et persisté — la reprise (already_done_chunks pré-rempli avec
  ces 2 tranches, bornes RÉELLES — pas nominales, voir real_start/real_end)
  ne doit rappeler Gemini QUE sur les 2 manquantes."""
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  common_kwargs = dict(
    source_id="s1", lowres_path="lowres.mp4", work_dir=str(tmp_path), platform="youtube",
    creator="chan", video_title="title", total_duration=1000.0,
    chunk_seconds=300.0, overlap_seconds=60.0, concurrency=3,
    gemini_model="gemini-x", prompt_version="contents-v4", thinking_level="MEDIUM", audio_language="fr",
  )

  # "Tentative 1" : les 4 tranches réussissent (pas encore de kill simulé ici,
  # juste pour obtenir les bornes RÉELLES exactes que la tentative 1 aurait
  # persistées avant d'être tuée).
  async def fake_detect_contents_attempt1(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    return [_content(5.0, 10.0)], 1, 1, 0, "raw-attempt1"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents_attempt1)
  _contents, *_rest, attempt1_results = await clipper_chunking.detect_contents_chunked(**common_kwargs)
  assert len(attempt1_results) == 4

  # Seules les tranches 0 et 1 ont persisté avant le kill (simulé : on ne
  # garde que leurs résultats, avec les bornes RÉELLES obtenues ci-dessus).
  already_done = {
    r["chunk_index"]: _cached_chunk(r["chunk_index"], r["chunk_start"], r["chunk_end"])
    for r in attempt1_results if r["chunk_index"] in (0, 1)
  }

  called_for = []
  async def fake_detect_contents_attempt2(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    chunk_start = kw["chunk_context"][0]
    called_for.append(chunk_start)
    return [_content(5.0, 10.0)], 1, 1, 0, f"raw-{chunk_start}"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents_attempt2)

  _contents, *_rest, chunk_results = await clipper_chunking.detect_contents_chunked(
    **common_kwargs, already_done_chunks=already_done,
  )

  assert len(called_for) == 2  # seulement les tranches manquantes (index 2 et 3)
  assert len(chunk_results) == 4
  assert chunk_results[0]["run_id"] == "run-0"
  assert chunk_results[1]["run_id"] == "run-1"
  assert chunk_results[0]["raw_text"] == "cached-raw"  # relu du cache, pas rappelé
  assert chunk_results[1]["raw_text"] == "cached-raw"


async def test_cached_chunk_with_different_model_is_replayed_not_reused(monkeypatch, tmp_path):
  """Garde-fou (brief phase A, résistance, suite, 2026-11-18, point 1) : une
  config différente (ex. GEMINI_MODEL changé entre deux tentatives) rend le
  cache inutilisable — rejoué plutôt que fusionné avec une tranche produite
  dans d'autres conditions."""
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  called = {"n": 0}
  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    called["n"] += 1
    return [_content(5.0, 10.0)], 1, 1, 0, "fresh-raw"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  already_done = {0: _cached_chunk(0, 0.0, 300.0, gemini_model="gemini-OLD")}

  _contents, *_rest, chunk_results = await clipper_chunking.detect_contents_chunked(
    "s1", "lowres.mp4", str(tmp_path), "youtube", "chan", "title", total_duration=300.0,
    chunk_seconds=600.0, overlap_seconds=180.0, concurrency=1,
    gemini_model="gemini-NEW", prompt_version="contents-v4", thinking_level="MEDIUM", audio_language="fr",
    already_done_chunks=already_done,
  )

  assert called["n"] == 1  # rejouée, pas réutilisée malgré l'entrée en cache
  assert chunk_results[0]["raw_text"] == "fresh-raw"


async def test_on_chunk_start_and_done_are_called_for_a_fresh_chunk(monkeypatch, tmp_path):
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    return [_content(5.0, 10.0)], 1, 2, 3, "raw"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  starts, dones = [], []
  async def on_start(index, real_start, real_end):
    starts.append((index, real_start, real_end))
    return f"run-{index}"
  async def on_done(run_id, raw_text, contents, in_tok, out_tok, think_tok):
    dones.append((run_id, raw_text, in_tok, out_tok, think_tok))

  _contents, *_rest, chunk_results = await clipper_chunking.detect_contents_chunked(
    "s1", "lowres.mp4", str(tmp_path), "youtube", "chan", "title", total_duration=300.0,
    chunk_seconds=600.0, overlap_seconds=180.0, concurrency=1,
    on_chunk_start=on_start, on_chunk_done=on_done,
  )

  assert len(starts) == 1
  assert dones == [("run-0", "raw", 1, 2, 3)]
  assert chunk_results[0]["run_id"] == "run-0"


async def test_on_chunk_failed_is_called_and_error_propagates(monkeypatch, tmp_path):
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  async def fake_detect_contents(*a, **kw):
    raise RuntimeError("Gemini indisponible")
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  failed = []
  async def on_start(index, real_start, real_end):
    return f"run-{index}"
  async def on_failed(run_id, error):
    failed.append((run_id, error))

  with pytest.raises(RuntimeError, match="Gemini indisponible"):
    await clipper_chunking.detect_contents_chunked(
      "s1", "lowres.mp4", str(tmp_path), "youtube", "chan", "title", total_duration=300.0,
      chunk_seconds=600.0, overlap_seconds=180.0, concurrency=1,
      on_chunk_start=on_start, on_chunk_failed=on_failed,
    )

  assert failed == [("run-0", "Gemini indisponible")]


async def test_per_chunk_results_carry_distinct_chunk_index_and_bounds(monkeypatch, tmp_path):
  async def fake_extract_chunk(job_id, source, start, end, output_path):
    return output_path
  monkeypatch.setattr(clipper_chunking.ffmpeg, "extract_chunk", fake_extract_chunk)

  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    return [], 1, 1, 0, "raw"
  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  _contents, *_rest, chunk_results = await clipper_chunking.detect_contents_chunked(
    "s1", "lowres.mp4", str(tmp_path), "youtube", "chan", "title", total_duration=1200.0,
    chunk_seconds=600.0, overlap_seconds=180.0, concurrency=3,
  )
  assert [r["chunk_index"] for r in chunk_results] == [0, 1, 2]
  # chunk_start/chunk_end stockés ici sont les bornes RÉELLES extraites (pas
  # les nominales) : real_start (ici = nominal, sonde ffprobe en échec sur un
  # fichier factice -> repli) + la marge de sécurité sur la durée, cappée à
  # total_duration (brief qualité, correctif keyframe natif YouTube).
  assert [r["chunk_start"] for r in chunk_results] == [0.0, 420.0, 840.0]
  assert [r["chunk_end"] for r in chunk_results] == [630.0, 1050.0, 1200.0]


# ── Intégration réelle : keyframe natif non maîtrisé (brief qualité, suite) ─
# Source synthétique à GOP fixe de 5s, comme une 360p téléchargée nativement
# chez YouTube (keyframes hors de notre contrôle, contrairement à notre
# propre réencodage). Seul gemini_clipper.detect_contents est mocké — tout
# le reste (ffmpeg.extract_chunk, ffmpeg.find_keyframe_at_or_before) tourne
# pour de vrai, sur un vrai fichier, pour valider le correctif plutôt que de
# re-mocker le mécanisme qu'on vérifie.

async def _make_gop_test_video(path: str, duration: int = 60, fps: int = 25, gop_seconds: int = 5) -> None:
  gop = fps * gop_seconds
  proc = await asyncio.create_subprocess_exec(
    "ffmpeg", "-y", "-f", "lavfi", "-i", f"testsrc=duration={duration}:size=320x240:rate={fps}",
    "-g", str(gop), "-keyint_min", str(gop), "-sc_threshold", "0",
    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
    path,
    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
  )
  await proc.wait()
  assert proc.returncode == 0, "génération de la vidéo de test (ffmpeg) a échoué"


async def test_find_keyframe_at_or_before_on_real_gop5_source(tmp_path):
  """Unitaire, direct sur ffmpeg.find_keyframe_at_or_before — isole la
  sonde elle-même de toute l'orchestration des tranches."""
  source = str(tmp_path / "source.mp4")
  await _make_gop_test_video(source, duration=60, fps=25, gop_seconds=5)

  assert await ffmpeg.find_keyframe_at_or_before(source, 0.0) == 0.0
  assert await ffmpeg.find_keyframe_at_or_before(source, 13.0) == pytest.approx(10.0, abs=0.1)
  assert await ffmpeg.find_keyframe_at_or_before(source, 10.0) == pytest.approx(10.0, abs=0.1)  # déjà un keyframe
  assert await ffmpeg.find_keyframe_at_or_before(source, 24.9) == pytest.approx(20.0, abs=0.1)


async def test_real_keyframe_snap_is_corrected_so_known_moment_lands_at_absolute_timecode(monkeypatch, tmp_path):
  source = str(tmp_path / "source.mp4")
  await _make_gop_test_video(source, duration=60, fps=25, gop_seconds=5)

  # total=60, chunk=22, overlap=9 -> step=13 -> nominal (0,22),(13,35),(26,48),(39,60).
  # La 2e tranche démarre nominalement à 13s, qui n'est PAS un keyframe
  # (GOP 5s : 0,5,10,15,...) -> le vrai début attendu après correction est 10s.
  calls: list[tuple[float, float]] = []

  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    chunk_start, chunk_end, _total = kw["chunk_context"]
    calls.append((chunk_start, chunk_end))
    if abs(chunk_start - 10.0) < 0.5:
      # Moment connu à 18.0-20.0 en ABSOLU -> 8.0-10.0 relatif à cette
      # tranche puisqu'elle démarre réellement à 10.0, pas à 13.0.
      content = {
        "format": "solo", "segments": [{"start": 8.0, "end": 10.0, "start_visual": "sv", "end_visual": "ev"}],
        "category": "funny", "theme": None,
        "display_title": "dt", "display_description": "dd",
        "publish_title": "pt", "publish_hook": "ph", "publish_description": "pd", "publish_hashtags": ["#a"],
        "score": 90, "reason": "r", "monetizable": True,
      }
      return [content], 1, 1, 0, "raw"
    return [], 0, 0, 0, "raw"

  monkeypatch.setattr(clipper_chunking.gemini_clipper, "detect_contents", fake_detect_contents)

  contents, *_rest = await clipper_chunking.detect_contents_chunked(
    "s1", source, str(tmp_path), "youtube", "chan", "title", total_duration=60.0,
    chunk_seconds=22.0, overlap_seconds=9.0, concurrency=2,
  )

  # La sonde a bien corrigé le début de la 2e tranche à 10.0 (pas 13.0) —
  # sinon aucun appel n'aurait jamais chunk_start proche de 10.0.
  assert any(abs(start - 10.0) < 0.5 for start, _end in calls)
  assert len(contents) == 1
  assert contents[0]["segments"][0]["start"] == pytest.approx(18.0, abs=0.01)
  assert contents[0]["segments"][0]["end"] == pytest.approx(20.0, abs=0.01)
