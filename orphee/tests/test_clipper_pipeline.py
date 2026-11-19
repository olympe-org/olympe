"""Robustesse du pipeline clipper (persistance immédiate, reprise /retry,
étapes non critiques, pas de purge sur échec, mode sans transcription).

Toute ressource externe réelle (réseau, ffmpeg, DB) est remplacée par des
doublures via la fixture `env` — seule la logique d'orchestration de
clipper_pipeline.py et le suivi par étape de clipper_store (en mémoire) sont
sous test.
"""
import pytest
from psycopg.types.json import Jsonb

from app import clipper_store, task_queue
from app.storage import paths
from app.services import clipper_pipeline
from app.services.clipper_errors import ClipperError

pytestmark = pytest.mark.asyncio


def _unwrap(v):
  return v.obj if isinstance(v, Jsonb) else v


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


def _async_raise(exc):
  async def f(*a, **kw):
    raise exc
  return f


def _done_step(message=None):
  return {"status": "done", "started_at": "t0", "finished_at": "t1", "error_code": None, "message": message}


GOOD_CONTENT = {
  "format": "solo",
  "segments": [{"start": 1.0, "end": 5.0, "start_visual": "sv", "end_visual": "ev"}],
  "category": "funny",
  "display_title": "dt", "display_description": "dd",
  "publish_title": "t", "publish_hook": "h", "publish_description": "d", "publish_hashtags": [],
  "score": 90, "reason": "r", "monetizable": True,
}


def _seed_source(source_id="s1", user_id="u1", **overrides):
  base = {
    "source_id": source_id, "user_id": user_id,
    "url": "https://www.twitch.tv/x/video/123", "platform": "twitch",
    "status": clipper_store.PENDING, "transcribe": True,
    "steps": {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS},
    "warnings": [], "message": None, "error": None, "error_code": None,
    "requested_start_seconds": 0.0, "requested_end_seconds": 60.0,
    "created_at": "2026-01-01T00:00:00+00:00", "updated_at": "2026-01-01T00:00:00+00:00",
  }
  base.update(overrides)
  clipper_store._put(base)
  return base


@pytest.fixture(autouse=True)
def clear_sources():
  clipper_store._sources.clear()
  yield
  clipper_store._sources.clear()


@pytest.fixture
def env(monkeypatch, tmp_path):
  """Isole run_analysis : `update_source` n'écrit plus qu'en mémoire (le vrai
  mécanisme testé), les chemins restent sous tmp_path, chaque primitive DB/
  email/réseau est un enregistreur d'appels plutôt qu'une vraie ressource."""

  async def fake_update_source(source_id, **kwargs):
    clipper_store.update_source_memory(source_id, **{k: _unwrap(v) for k, v in kwargs.items()})
  monkeypatch.setattr(clipper_store, "update_source", fake_update_source)

  monkeypatch.setattr(clipper_store, "set_gemini_alert_sent", _async_value(None))
  monkeypatch.setattr(clipper_store, "gemini_alert_already_sent", _async_value(False))
  monkeypatch.setattr(clipper_store, "db_record_step_history", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_get_done_gemini_chunks", _async_value({}))

  # Brief phase B, tâche 3, 2026-11-18 : écritures réelles introduites par le
  # garde-fou argent — jamais touchées par défaut dans ces tests
  # d'orchestration (voir test_clipper_billing_and_budget.py et test_budget.py
  # pour leur propre comportement, isolément).
  monkeypatch.setattr(clipper_store, "db_log_global_cost", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_activate_billing_kill_switch", _async_value(None))
  monkeypatch.setattr(clipper_pipeline.budget, "assert_launch_allowed", _async_value(None))

  # Baseline explicite, indépendante de l'environnement réel du conteneur
  # (brief qualité, analyse par tranches) : CLIPPER_ANALYSIS_MODE est lu une
  # fois à l'import de clipper_pipeline, donc figé pour tout le process
  # pytest — sur un conteneur dev où il vaut "chunked" (test réel en cours),
  # tous les tests de ce fichier basculeraient sur ce chemin sans cette
  # ligne. Le test chunked dédié le remet à "chunked" lui-même.
  monkeypatch.setattr(clipper_pipeline, "CLIPPER_ANALYSIS_MODE", "single")

  calls = {
    "record_success": [], "record_empty": [], "record_failure": [],
    "insert_moments": [], "set_thumbnail": [], "supersede_moments": [], "purge": [], "emails": [],
    "existing_moments": [], "gemini_runs": [], "update_moment_verify": [],
  }

  async def fake_record_success(*a, **kw):
    calls["record_success"].append((a, kw))
  monkeypatch.setattr(clipper_store, "db_record_success", fake_record_success)

  async def fake_record_empty(*a, **kw):
    calls["record_empty"].append((a, kw))
  monkeypatch.setattr(clipper_store, "db_record_empty", fake_record_empty)

  async def fake_record_failure(*a, **kw):
    calls["record_failure"].append((a, kw))
  monkeypatch.setattr(clipper_store, "db_record_failure", fake_record_failure)

  async def fake_get_moments(source_id, include_all=False):
    return calls["existing_moments"]
  monkeypatch.setattr(clipper_store, "db_get_moments", fake_get_moments)

  async def fake_insert_moments(source_id, contents, gemini_run_id=None):
    calls["insert_moments"].append((source_id, contents, gemini_run_id))
    return [f"m{i}" for i in range(len(contents))]
  monkeypatch.setattr(clipper_store, "db_insert_moments", fake_insert_moments)

  async def fake_set_thumbnail(moment_id, path):
    calls["set_thumbnail"].append((moment_id, path))
  monkeypatch.setattr(clipper_store, "db_set_moment_thumbnail", fake_set_thumbnail)

  async def fake_insert_gemini_run(*a, **kw):
    calls["gemini_runs"].append((a, kw))
    return f"run{len(calls['gemini_runs'])}"
  monkeypatch.setattr(clipper_store, "db_insert_gemini_run", fake_insert_gemini_run)

  async def fake_start_gemini_chunk_run(*a, **kw):
    calls["gemini_runs"].append((a, kw))
    return f"run{len(calls['gemini_runs'])}"
  monkeypatch.setattr(clipper_store, "db_start_gemini_chunk_run", fake_start_gemini_chunk_run)
  monkeypatch.setattr(clipper_store, "db_finish_gemini_chunk_run", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_fail_gemini_chunk_run", _async_value(None))

  async def fake_supersede_moments(source_id):
    calls["supersede_moments"].append(source_id)
  monkeypatch.setattr(clipper_store, "db_supersede_moments", fake_supersede_moments)

  async def fake_update_moment_verify(moment_id, *a, **kw):
    calls["update_moment_verify"].append((moment_id, a, kw))
  monkeypatch.setattr(clipper_store, "db_update_moment_verify", fake_update_moment_verify)

  def fake_delete_path(path, reason):
    if path.startswith(paths.sources_root()):  # le dossier temporaire de l'exécution ne compte pas
      calls["purge"].append((path, reason))
    return 0
  monkeypatch.setattr(clipper_pipeline.fsops, "delete_path", fake_delete_path)

  async def fake_email(*a, **kw):
    calls["emails"].append(a)
  monkeypatch.setattr(clipper_pipeline, "send_clipper_moments_ready", fake_email)
  monkeypatch.setattr(clipper_pipeline, "send_clipper_analysis_failed", fake_email)
  # send_gemini_quota_alert est maintenant appelée depuis budget.py (brief
  # phase C, tâche 5 : handle_billing_exhausted partagé avec
  # clipper_extract_transcribe.py) — jamais directement par clipper_pipeline.
  monkeypatch.setattr(clipper_pipeline.budget, "send_gemini_quota_alert", fake_email)

  monkeypatch.setattr(clipper_pipeline, "_download_range", _async_value(None))
  monkeypatch.setattr(clipper_pipeline, "_make_lowres_and_audio", _async_value(None))
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "make_proxy_720p", _async_value(None))
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "extract_frame", _async_value(None))
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "extract_verify_clip", _async_value(None))
  # Défaut : tout fichier "done" dans `resume` est traité comme valide (brief
  # phase A, résistance, 2026-11-18) — sans ce défaut, les chemins factices
  # des tests existants ("raw.mp4", "lowres.mp4"...) échoueraient la
  # revalidation ffprobe RÉELLE (fichier inexistant sous tmp_path) et
  # déclencheraient une régénération non voulue par ces tests-là. Les tests
  # dédiés à la revalidation (plus bas) écrasent ce mock localement.
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "ensure_valid_media", _async_value(None))
  monkeypatch.setattr(
    clipper_pipeline.gemini_verify, "verify_content",
    _async_value({
      "match": True, "worth_a_clip": True, "what_happens": "rien de spécial",
      "corrected_title": None, "corrected_hook": None, "corrected_description": None,
      "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
    }),
  )

  return calls


# ── Point 1 : persistance immédiate Gemini/Whisper avant recalage ──────────

async def test_gemini_and_whisper_persisted_before_recalibrate_even_on_crash(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_value(([dict(GOOD_CONTENT)], 100, 200, 10, '{"contents": []}')),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_value([{"word": "hi", "start": 1.0, "end": 1.2}]),
  )
  monkeypatch.setattr(
    clipper_pipeline, "recalibrate_moments",
    lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom au recalage")),
  )

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title")

  stored = clipper_store.get_source("s1")
  # Le pipeline a bien fini en échec (le recalage a planté)...
  assert stored["status"] == clipper_store.FAILED
  assert stored["steps"]["recalibrate"]["status"] == "failed"
  # ...mais Gemini et Whisper, déjà payés, sont en base malgré tout.
  assert stored["gemini_contents_raw"] == [GOOD_CONTENT]
  assert stored["gemini_raw_text"] == '{"contents": []}'
  assert stored["gemini_input_tokens"] == 100
  assert stored["gemini_output_tokens"] == 200
  assert stored["gemini_thinking_tokens"] == 10
  assert stored["transcript_words_raw"] == [{"word": "hi", "start": 1.0, "end": 1.2}]
  assert stored["steps"]["gemini"]["status"] == "done"
  assert stored["steps"]["whisper"]["status"] == "done"


# ── Notification uniquement sur échec DÉFINITIF (brief phase A, résistance,
# 2026-11-18) : une tentative transitoire intermédiaire ne doit jamais
# spammer l'utilisateur, juste signaler un retry en cours. ─────────────────

def _seed_failing_recalibrate(monkeypatch):
  _seed_source()
  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_value(([dict(GOOD_CONTENT)], 100, 200, 10, '{"contents": []}')),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_value([{"word": "hi", "start": 1.0, "end": 1.2}]),
  )
  monkeypatch.setattr(
    clipper_pipeline, "recalibrate_moments",
    lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("boom au recalage")),
  )


async def test_transient_failure_on_intermediate_attempt_does_not_notify(env, monkeypatch):
  _seed_failing_recalibrate(monkeypatch)

  await clipper_pipeline.run_analysis(
    "s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", attempt=1, max_attempts=3,
  )

  stored = clipper_store.get_source("s1")
  # Visible comme un retry en cours, PAS comme un échec : la file va
  # réessayer automatiquement (transient, tentative 1/3).
  assert stored["status"] == clipper_store.ANALYZING
  assert stored["message"] == "Nouvelle tentative en cours (1/3)..."
  assert env["emails"] == []
  assert env["record_failure"] == []


async def test_transient_failure_on_last_attempt_notifies_and_counts(env, monkeypatch):
  _seed_failing_recalibrate(monkeypatch)

  await clipper_pipeline.run_analysis(
    "s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", attempt=3, max_attempts=3,
  )

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.FAILED
  assert len(env["emails"]) == 1
  assert len(env["record_failure"]) == 1


async def test_permanent_failure_notifies_immediately_even_with_attempts_left(env, monkeypatch):
  """Un code permanent (ex. vidéo privée) ne doit jamais attendre l'épuisement
  des tentatives : réessayer la même requête échouera à nouveau à coup sûr."""
  _seed_source()
  monkeypatch.setattr(
    clipper_pipeline, "_download_range",
    _async_raise(ClipperError("SOURCE_PRIVATE", "Cette vidéo est privée.")),
  )

  await clipper_pipeline.run_analysis(
    "s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", attempt=1, max_attempts=3,
  )

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.FAILED
  assert len(env["emails"]) == 1
  assert len(env["record_failure"]) == 1


# ── Point 5 : pas de purge sur échec ────────────────────────────────────────

async def test_failure_never_purges_files(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline, "_download_range", _async_raise(ClipperError("SOURCE_UNSUPPORTED", "nope")))
  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_raise(AssertionError("Gemini ne doit jamais être appelé si le téléchargement a déjà échoué")),
  )

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title")

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.FAILED
  assert stored["error_code"] == "SOURCE_UNSUPPORTED"
  assert env["purge"] == []
  assert len(env["record_failure"]) == 1


# ── Point 3 : étapes non critiques → analyzed + warnings ───────────────────

async def test_thumbnails_failure_is_non_critical_leaves_analyzed_with_warning(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([dict(GOOD_CONTENT)], 10, 20, 0, "{}")))
  monkeypatch.setattr(clipper_pipeline.transcribe_service, "transcribe_words", _async_value([]))
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "extract_frame", _async_raise(RuntimeError("ffmpeg a planté")))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title")

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert stored["steps"]["thumbnails"]["status"] == "failed"
  assert any("Miniatures indisponibles" in w for w in stored["warnings"])
  # Le reste de l'analyse (crédit, contenus) n'est pas affecté par ce ratage.
  assert len(env["record_success"]) == 1
  assert len(env["insert_moments"]) == 1


async def test_proxy_failure_is_non_critical_leaves_analyzed_with_warning(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([dict(GOOD_CONTENT)], 10, 20, 0, "{}")))
  monkeypatch.setattr(clipper_pipeline.transcribe_service, "transcribe_words", _async_value([]))
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "make_proxy_720p", _async_raise(RuntimeError("ffmpeg a planté")))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title")

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert stored["steps"]["proxy_720p"]["status"] == "failed"
  assert any("Aperçu vidéo" in w for w in stored["warnings"])
  assert stored.get("proxy_path") is None


# ── Point 7 : transcribe=false → recalage par silence, pas de Whisper ──────

async def test_transcribe_false_skips_whisper_and_recalibrates_by_silence(env, monkeypatch):
  _seed_source(transcribe=False)
  raw_content = dict(GOOD_CONTENT, segments=[{"start": 10.0, "end": 20.0}])
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([raw_content], 10, 20, 0, "{}")))
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("Whisper ne doit jamais être appelé si transcribe=false")),
  )
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "detect_silences", _async_value([(9.8, 10.05), (19.9, 20.3)]))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=False)

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert stored["steps"]["whisper"]["status"] == "skipped"
  assert stored["steps"]["recalibrate"]["status"] == "done"
  assert len(env["insert_moments"]) == 1
  seg = env["insert_moments"][0][1][0]["segments"][0]
  # Les bornes retenues sont celles du silence le plus proche, pas celles
  # brutes de Gemini (10.0/20.0) : la voie silence a bien été prise.
  assert seg["start"] == pytest.approx(10.05)
  assert seg["end"] == pytest.approx(19.9)


# ── Confirmation : une tentative automatique de la file après un échec
# métier ne rejoue JAMAIS Gemini/Whisper/verify déjà sauvegardés (brief
# phase A, résistance, 2026-11-18, point 2 du brief suivant). ──────────────

async def test_automatic_retry_after_transient_failure_never_recalls_paid_steps(env, monkeypatch):
  """Simule exactement ce que fait la file en cas d'échec transitoire :
  Gemini/Whisper/verify réussissent et persistent, puis une panne
  transitoire SURVIENT PLUS LOIN (ici : l'insertion des moments, un hoquet
  DB) ; la tentative automatique suivante (même source_id, resume relu
  depuis l'état courant — exactement ce que fait
  clipper_task_handler.ensure_source_in_memory) ne doit JAMAIS les
  rappeler : ils sont déjà payés et déjà en base."""
  _seed_source()
  monkeypatch.setattr(clipper_pipeline, "recalibrate_moments", lambda contents_raw, words: contents_raw)

  gemini_calls = []
  async def fake_detect_contents(*a, **kw):
    gemini_calls.append((a, kw))
    return [dict(GOOD_CONTENT)], 100, 200, 10, '{"contents": []}'
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", fake_detect_contents)

  whisper_calls = []
  async def fake_transcribe_words(*a, **kw):
    whisper_calls.append((a, kw))
    return [{"word": "hi", "start": 1.0, "end": 1.2}]
  monkeypatch.setattr(clipper_pipeline.transcribe_service, "transcribe_words", fake_transcribe_words)

  verify_calls = []
  async def fake_verify_content(*a, **kw):
    verify_calls.append((a, kw))
    return {
      "match": True, "worth_a_clip": True, "what_happens": "rien de spécial",
      "corrected_title": None, "corrected_hook": None, "corrected_description": None,
      "input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
    }
  monkeypatch.setattr(clipper_pipeline.gemini_verify, "verify_content", fake_verify_content)

  # L'insertion échoue la 1ère fois (hoquet transitoire simulé), APRÈS que
  # Gemini/Whisper/verify ont déjà tourné et persisté — réussit la 2e fois
  # (tentative automatique suivante).
  attempts_made = {"n": 0}
  async def flaky_insert_moments(source_id, contents, gemini_run_id=None):
    attempts_made["n"] += 1
    if attempts_made["n"] == 1:
      raise RuntimeError("hoquet DB transitoire")
    env["insert_moments"].append((source_id, contents, gemini_run_id))
    return [f"m{i}" for i in range(len(contents))]
  monkeypatch.setattr(clipper_store, "db_insert_moments", flaky_insert_moments)

  # ── Tentative 1 : échoue après Gemini/Whisper/verify, transitoire ────────
  await clipper_pipeline.run_analysis(
    "s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", attempt=1, max_attempts=3,
  )

  after_attempt_1 = clipper_store.get_source("s1")
  assert after_attempt_1["status"] == clipper_store.ANALYZING  # pas FAILED : retry automatique à venir
  assert len(gemini_calls) == 1
  assert len(whisper_calls) == 1
  assert len(verify_calls) == 1
  assert env["emails"] == []  # tentative intermédiaire : pas de mail

  # ── Tentative automatique 2 : même source_id, resume relu (comme le ferait
  # clipper_task_handler) ─────────────────────────────────────────────────
  resume = clipper_store.get_source("s1")
  await clipper_pipeline.run_analysis(
    "s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title",
    resume=resume, attempt=2, max_attempts=3,
  )

  after_attempt_2 = clipper_store.get_source("s1")
  assert after_attempt_2["status"] == clipper_store.ANALYZED
  # Jamais rappelés une deuxième fois (déjà payés, déjà en base depuis la 1ère tentative).
  assert len(gemini_calls) == 1
  assert len(whisper_calls) == 1
  assert len(verify_calls) == 1
  assert len(env["insert_moments"]) == 1


# ── Point 4 : /retry ─────────────────────────────────────────────────────────

async def test_retry_after_download_failure_with_later_steps_already_done_does_not_recall_gemini(env, monkeypatch):
  """Bug réel constaté (brief qualité, 2026-11-17, source
  4945a4e4-0413-4ff6-927d-68b83ce2e503) : le téléchargement natif YouTube
  lance le raw en tâche de fond PENDANT que gemini/whisper/recalibrate/
  proxy_720p tournent déjà — `download` peut donc encore être `failed` alors
  que des étapes qui viennent APRÈS lui dans ALL_STEPS ont déjà réussi.
  L'ancien _steps_to_run (reprise au premier pas non `done`, puis TOUT le
  reste de la liste en bloc) aurait alors inclus gemini dans steps_to_run et
  l'aurait fait rappeler — et rebillé — sur un simple /retry SANS force=true,
  sans même que le garde-fou force=true s'applique (il ne regarde que
  `only_steps`, jamais rempli sur une reprise « au premier pas incomplet »)."""
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  steps["download"] = {"status": "failed", "started_at": "t0", "finished_at": "t1", "error_code": "INTERNAL", "message": "boom"}
  for s in ("lowres_audio", "gemini", "recalibrate", "proxy_720p"):
    steps[s] = _done_step()
  steps["whisper"] = {"status": "skipped", "started_at": "t0", "finished_at": "t1", "error_code": None, "message": None}

  _seed_source(
    status=clipper_store.FAILED, steps=steps, transcribe=False,
    lowres_path="lowres.mp4", audio_path="audio.mp3", proxy_path="proxy.mp4",
    gemini_contents_raw=[dict(GOOD_CONTENT)], gemini_run_id="run0",
    gemini_input_tokens=100, gemini_output_tokens=50, gemini_thinking_tokens=10,
  )
  env["existing_moments"] = []  # jamais inséré : le premier essai a planté avant

  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_raise(AssertionError("Gemini ne doit pas être rappelé — déjà en base")),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("Whisper ne doit pas être rappelé — transcribe=false")),
  )
  # Le download, lui, réussit cette fois (c'est ce qui a planté la 1ère fois).
  monkeypatch.setattr(clipper_pipeline, "_download_range", _async_value("codec h264 (1080p)"))
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "detect_silences", _async_value([]))

  plan = await clipper_pipeline.prepare_retry("s1", "u1", None, False)
  assert plan["steps_to_run"] == ["download", "thumbnails", "verify"]
  assert plan["new_cost_may_be_incurred"] is False  # pas gemini/whisper dans steps_to_run

  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert stored["steps"]["download"]["status"] == "done"
  assert stored["steps"]["thumbnails"]["status"] in ("done", "failed")  # non critique, peu importe lequel ici
  assert stored["steps"]["verify"]["status"] in ("done", "failed", "skipped")
  assert len(env["insert_moments"]) == 1  # les contenus résumés, insérés une seule fois


async def test_retry_after_thumbnails_crash_does_not_recall_gemini_or_whisper(env, monkeypatch):
  """Scénario exact de l'incident : gemini/whisper déjà réussis et persistés,
  crash aux miniatures — la reprise ne doit jamais repayer Gemini/Whisper."""
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate"):
    steps[s] = _done_step()
  _seed_source(
    status=clipper_store.FAILED, steps=steps,
    raw_path="raw.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=200, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )

  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_raise(AssertionError("Gemini ne doit pas être rappelé")),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("Whisper ne doit pas être rappelé")),
  )

  plan = await clipper_pipeline.prepare_retry("s1", "u1", None, False)
  assert plan["steps_to_run"] == ["thumbnails", "proxy_720p", "verify"]
  assert plan["new_cost_may_be_incurred"] is False

  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  # Seule vraie réussite de ce cycle (l'essai précédent avait FAILED, jamais
  # chargé) : un seul crédit consommé, pas un de plus pour la reprise.
  assert len(env["record_success"]) == 1


# ── Revalidation ffprobe avant réutilisation (brief phase A, résistance,
# 2026-11-18) : un fichier marqué "done" mais absent/corrompu doit se
# régénérer automatiquement, SANS jamais rappeler Gemini/Whisper. ─────────

async def test_corrupt_proxy_file_triggers_redownload_without_recalling_gemini(env, monkeypatch):
  """`download` est marqué done avec ses dérivés déjà en base — mais le proxy
  s'avère corrompu (ex. tué en plein merge lors d'une tentative précédente) :
  la reprise doit le redétecter et retélécharger, jamais juste faire
  confiance au statut "done", et jamais rappeler Gemini/Whisper (déjà payés,
  déjà en base) pour autant."""
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate", "proxy_720p"):
    steps[s] = _done_step()
  _seed_source(
    status=clipper_store.FAILED, steps=steps,
    proxy_path="proxy.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=200, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )

  async def fail_only_proxy(path):
    if path == "proxy.mp4":
      raise ClipperError("SOURCE_FILE_CORRUPT", f"Fichier vidéo/audio invalide ou incomplet ({path}) : moov atom not found")
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "ensure_valid_media", fail_only_proxy)

  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_raise(AssertionError("Gemini ne doit pas être rappelé — un fichier corrompu n'est pas un retry force=true")),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("Whisper ne doit pas être rappelé")),
  )

  redownload_calls = []
  async def fake_download_range(*a, **kw):
    redownload_calls.append((a, kw))
    return "codec h264 (1080p)"
  monkeypatch.setattr(clipper_pipeline, "_download_range", fake_download_range)

  plan = await clipper_pipeline.prepare_retry("s1", "u1", None, False)
  # steps_to_run ne sait rien de la corruption (calculé avant toute I/O) —
  # c'est bien run_analysis, via _done_and_valid, qui la détecte et force
  # la régénération malgré un plan qui ne prévoyait pas "download".
  assert "download" not in plan["steps_to_run"]

  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  assert len(redownload_calls) == 1  # le fichier corrompu a bien déclenché un nouveau téléchargement
  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert any("corrompu" in w for w in stored["warnings"])


async def test_valid_cached_files_are_reused_without_regenerating(env, monkeypatch):
  """Contre-épreuve : si les fichiers sont bien valides, aucune régénération
  ne doit avoir lieu (pas de régression introduite par la revalidation)."""
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate", "proxy_720p"):
    steps[s] = _done_step()
  _seed_source(
    status=clipper_store.FAILED, steps=steps,
    proxy_path="proxy.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=200, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )
  # env mocke déjà ensure_valid_media en succès par défaut — pas besoin de le
  # refaire ici, c'est exactement ce qu'on veut vérifier.

  redownload_calls = []
  async def fake_download_range(*a, **kw):
    redownload_calls.append((a, kw))
    return "codec h264 (1080p)"
  monkeypatch.setattr(clipper_pipeline, "_download_range", fake_download_range)

  plan = await clipper_pipeline.prepare_retry("s1", "u1", None, False)
  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  assert redownload_calls == []
  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert stored["proxy_path"] == "proxy.mp4"  # jamais réécrit : le fichier existant a été réutilisé tel quel


async def test_retry_without_force_rejects_rerunning_already_done_gemini(env):
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  steps["gemini"] = _done_step()
  _seed_source(status=clipper_store.FAILED, steps=steps, gemini_contents_raw=[dict(GOOD_CONTENT)])

  with pytest.raises(ClipperError) as exc_info:
    await clipper_pipeline.prepare_retry("s1", "u1", ["gemini"], False)
  assert "force=true" in exc_info.value.message


async def test_retry_force_true_reruns_gemini_and_accumulates_tokens_with_warning(env, monkeypatch):
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate", "proxy_720p", "verify"):
    steps[s] = _done_step()
  _seed_source(
    status=clipper_store.FAILED, steps=steps,
    raw_path="raw.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3", proxy_path="proxy.mp4",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=50, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )

  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_value(([dict(GOOD_CONTENT, score=95)], 20, 30, 5, '{"contents": []}')),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("Whisper ne doit pas être rappelé (non forcé)")),
  )

  plan = await clipper_pipeline.prepare_retry("s1", "u1", ["gemini"], True)
  assert plan["new_cost_may_be_incurred"] is True

  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  stored = clipper_store.get_source("s1")
  assert stored["gemini_input_tokens"] == 120    # 100 + 20
  assert stored["gemini_output_tokens"] == 80    # 50 + 30
  assert stored["gemini_thinking_tokens"] == 15  # 10 + 5
  assert any("force=true" in w for w in stored["warnings"])


async def test_retry_force_true_replaces_existing_moments_with_new_contents(env, monkeypatch):
  """Bug réel constaté (brief variabilité, 2026-11-17) : un /retry force=true
  sur gemini rappelait bien Gemini (facturé, tokens cumulés) mais, la source
  étant déjà `analyzed` avec des moments en base depuis le run précédent, la
  branche `existing_moments` ne faisait que patcher la miniature sans jamais
  insérer les nouveaux contenus — le client recevait indéfiniment les moments
  du tout premier run, quel que soit ce que Gemini venait de renvoyer.

  Le correctif ne supprime jamais les anciens moments (clip_settings/rendus
  existants y restent attachés) : il les marque `superseded` et insère les
  nouveaux, rattachés au nouveau gemini_run_id (brief versionnement, suite)."""
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate", "proxy_720p", "verify"):
    steps[s] = _done_step()

  _seed_source(
    status=clipper_store.ANALYZED, steps=steps,
    raw_path="raw.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3", proxy_path="proxy.mp4",
    gemini_contents_raw=[dict(GOOD_CONTENT)], gemini_run_id="run0",
    gemini_input_tokens=100, gemini_output_tokens=50, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )
  # Simule les moments déjà persistés par le run précédent (celui dont le
  # contenu, ci-dessus, a le score 90) — toujours actifs (superseded_at NULL)
  # tant qu'aucun nouveau run n'est venu les remplacer.
  env["existing_moments"] = [{"id": "old-m1", "thumbnail_path": None, "score": 90}]

  new_content = dict(GOOD_CONTENT, title="nouveau titre", hook="nouveau hook", score=42)
  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_value(([new_content], 20, 30, 5, '{"contents": [...]}')),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("Whisper ne doit pas être rappelé (non forcé)")),
  )

  plan = await clipper_pipeline.prepare_retry("s1", "u1", ["gemini"], True)
  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  # Les anciens moments sont marqués remplacés (jamais supprimés) et les
  # nouveaux sont insérés, rattachés au run Gemini qui vient de les produire.
  assert env["supersede_moments"] == ["s1"]
  assert len(env["insert_moments"]) == 1
  _, inserted, gemini_run_id = env["insert_moments"][0]
  assert len(inserted) == 1
  assert gemini_run_id == "run1"  # le run inséré par CE retry (fake_insert_gemini_run)
  # Segments/thumbnail_path sont légitimement retouchés en aval (recalage sur
  # les mots, miniatures) — c'est le contenu rédactionnel du nouveau run
  # (titre/hook/score) qui doit avoir remplacé l'ancien (score 90).
  assert inserted[0]["title"] == "nouveau titre"
  assert inserted[0]["hook"] == "nouveau hook"
  assert inserted[0]["score"] == 42
  assert env["set_thumbnail"] == []
  # L'historique garde une trace du nouvel appel (brief variabilité) —
  # gemini_raw_text/gemini_contents_raw en base, eux, sont écrasés.
  assert len(env["gemini_runs"]) == 1


async def test_retry_on_already_analyzed_source_does_not_double_charge_credit(env, monkeypatch):
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate", "proxy_720p", "verify"):
    steps[s] = _done_step()
  steps["thumbnails"] = {"status": "failed", "started_at": "t", "finished_at": "t", "error_code": "INTERNAL", "message": "boom"}

  _seed_source(
    status=clipper_store.ANALYZED, steps=steps, warnings=["Miniatures indisponibles pour cette analyse."],
    raw_path="raw.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3", proxy_path="proxy.mp4",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=50, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )
  env["existing_moments"] = [{"id": "existing-m1", "thumbnail_path": None, "score": 90}]

  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_raise(AssertionError("ne doit pas être rappelé")),
  )
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(AssertionError("ne doit pas être rappelé")),
  )

  plan = await clipper_pipeline.prepare_retry("s1", "u1", ["thumbnails"], False)
  await clipper_pipeline.run_analysis(**plan["run_kwargs"])

  assert env["record_success"] == []    # déjà chargé la première fois, jamais une 2e
  assert env["insert_moments"] == []    # contenus déjà en base, pas de doublon
  assert len(env["set_thumbnail"]) == 1  # juste la miniature mise à jour


# ── verify : worth_a_clip prime, correction sur les 6 champs (brief qualité, suite) ──

def _verify_result(**overrides) -> dict:
  base = {
    "match": True, "worth_a_clip": True, "what_happens": "rien de spécial",
    "corrected_display_title": None, "corrected_display_description": None,
    "corrected_publish_title": None, "corrected_publish_hook": None,
    "corrected_publish_description": None, "corrected_publish_hashtags": None,
    "input_tokens": 1, "output_tokens": 2, "thinking_tokens": 0,
  }
  base.update(overrides)
  return base


async def test_verify_one_content_worth_a_clip_false_rejects_regardless_of_match(env, monkeypatch):
  # Scène banale bien décrite par le texte proposé (match=true) mais sans
  # aucune valeur en soi : doit être rejetée, pas gardée sous prétexte
  # qu'elle correspond au texte (brief qualité, suite, 2026-11-17).
  monkeypatch.setattr(
    clipper_pipeline.gemini_verify, "verify_content",
    _async_value(_verify_result(match=True, worth_a_clip=False)),
  )
  status, _what, corrected, *_ = await clipper_pipeline._verify_one_content(
    "s1", "lowres.mp4", "/tmp", 0, dict(GOOD_CONTENT), "français", None,
  )
  assert status == "verify_rejected"
  assert corrected == {}


async def test_verify_one_content_match_false_always_rejects_never_renames(env, monkeypatch):
  # Règle simplifiée (brief qualité, suite, 2026-11-17) : match=false ->
  # TOUJOURS rejeté, même si worth_a_clip=true et que Gemini propose des
  # textes corrigés plausibles — c'est exactement le bug réel constaté
  # (repérage temporel décalé de 8 min, renommé plutôt que rejeté).
  monkeypatch.setattr(
    clipper_pipeline.gemini_verify, "verify_content",
    _async_value(_verify_result(
      match=False, worth_a_clip=True,
      corrected_display_title="Titre FR", corrected_display_description="Description FR",
      corrected_publish_title="Title", corrected_publish_hook="Hook",
      corrected_publish_description="Description", corrected_publish_hashtags=["#a", "#b"],
    )),
  )
  status, _what, corrected, *_ = await clipper_pipeline._verify_one_content(
    "s1", "lowres.mp4", "/tmp", 0, dict(GOOD_CONTENT), "français", None,
  )
  assert status == "verify_rejected"
  assert corrected == {}


async def test_verify_one_content_minor_correction_when_match_true(env, monkeypatch):
  # verified_corrected ne sert plus qu'à une retouche mineure (match=true,
  # un détail précis à ajuster) — ici juste le hook, le reste inchangé.
  monkeypatch.setattr(
    clipper_pipeline.gemini_verify, "verify_content",
    _async_value(_verify_result(match=True, worth_a_clip=True, corrected_publish_hook="Hook plus précis")),
  )
  status, _what, corrected, *_ = await clipper_pipeline._verify_one_content(
    "s1", "lowres.mp4", "/tmp", 0, dict(GOOD_CONTENT), "français", None,
  )
  assert status == "verified_corrected"
  assert corrected["publish_hook"] == "Hook plus précis"
  assert corrected["display_title"] is None  # pas retouché, reste tel quel côté routeur


async def test_verify_one_content_match_true_no_corrections_is_plain_verified(env, monkeypatch):
  monkeypatch.setattr(
    clipper_pipeline.gemini_verify, "verify_content",
    _async_value(_verify_result(match=True, worth_a_clip=True)),
  )
  status, _what, corrected, *_ = await clipper_pipeline._verify_one_content(
    "s1", "lowres.mp4", "/tmp", 0, dict(GOOD_CONTENT), "français", None,
  )
  assert status == "verified"
  assert corrected == {}


# ── CLIPPER_ANALYSIS_MODE=chunked (brief qualité, analyse par tranches) ────

async def test_chunked_resume_with_unresolved_thinking_level_reuses_done_chunk(env, monkeypatch):
  """Bug réel corrigé (2026-11-18, source a8a26057) : thinking_level=None
  (jamais explicitement surchargé par l'appelant, comme c'est le cas le
  plus courant) ne doit JAMAIS empêcher la réutilisation d'une tranche déjà
  réussie à une tentative précédente — la comparaison doit se faire sur la
  valeur EFFECTIVE résolue des deux côtés, pas sur le paramètre brut. Ce
  test appelle clipper_pipeline._detect_and_transcribe exactement comme le
  ferait run_analysis (pas detect_contents_chunked directement : le bug
  était dans la façon dont clipper_pipeline construit cet appel, pas dans
  clipper_chunking lui-même)."""
  monkeypatch.setattr(clipper_pipeline, "CLIPPER_ANALYSIS_MODE", "chunked")
  monkeypatch.setattr(clipper_pipeline, "GEMINI_THINKING_LEVEL", "MEDIUM")  # défaut serveur

  # Fausse "base" en mémoire pour orphee_clipper_gemini_runs — implémente le
  # même contrat que les vraies fonctions (écrit par _on_chunk_start/done,
  # relu par db_get_done_gemini_chunks), pour que la 2e tentative relise
  # VRAIMENT ce que la 1ère a écrit, à travers la vraie logique de
  # comparaison (_cached_chunk_is_reusable, non mockée).
  fake_runs: dict[str, dict] = {}

  async def fake_start(source_id, chunk_index, attempt, chunk_start, chunk_end, model, prompt_version, thinking_level, audio_language=None):
    run_id = f"run-{chunk_index}-{attempt}"
    fake_runs[run_id] = {
      "id": run_id, "chunk_index": chunk_index, "status": "started",
      "chunk_start_seconds": chunk_start, "chunk_end_seconds": chunk_end,
      "gemini_model": model, "prompt_version": prompt_version,
      "thinking_level": thinking_level, "audio_language": audio_language,
    }
    return run_id

  async def fake_finish(run_id, raw_text, contents, in_tok, out_tok, think_tok, task_id=None, worker_id=None, lease_token=None):
    fake_runs[run_id].update(
      status="done", raw_text=raw_text, contents_raw=contents,
      input_tokens=in_tok, output_tokens=out_tok, thinking_tokens=think_tok,
    )
    return True

  async def fake_get_done(source_id):
    done = [r for r in fake_runs.values() if r["status"] == "done"]
    by_index: dict[int, dict] = {}
    for r in done:
      by_index[r["chunk_index"]] = r  # le plus récent gagne (ordre d'insertion ici = ordre chrono)
    return by_index

  monkeypatch.setattr(clipper_store, "db_start_gemini_chunk_run", fake_start)
  monkeypatch.setattr(clipper_store, "db_finish_gemini_chunk_run", fake_finish)
  monkeypatch.setattr(clipper_store, "db_get_done_gemini_chunks", fake_get_done)

  gemini_calls = []
  async def fake_detect_contents(chunk_path, platform, creator, video_title, chunk_duration, **kw):
    chunk_start = kw["chunk_context"][0]
    gemini_calls.append(chunk_start)
    return [dict(GOOD_CONTENT)], 10, 5, 0, f"raw-{chunk_start}"
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", fake_detect_contents)
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "extract_chunk", _async_value("chunk.mp4"))

  _seed_source(transcribe=False)

  # Tentative 1 : thinking_level JAMAIS précisé (None) — cas le plus courant,
  # celui qui a déclenché le bug. 2 tranches, toutes deux réussissent ici
  # (pas de kill simulé : juste prouver que la reprise, même sans kill,
  # réutilise correctement).
  await clipper_pipeline._detect_and_transcribe(
    "s1", "lowres.mp4", "audio.mp3", "youtube", "chan", "title", range_duration=900.0,
    transcribe=False, thinking_level=None, attempt=1,
  )
  assert len(gemini_calls) == 2

  # Tentative 2 : MÊME source, thinking_level toujours None (même défaut
  # serveur) — aucune des 2 tranches ne doit être rappelée.
  gemini_calls.clear()
  await clipper_pipeline._detect_and_transcribe(
    "s1", "lowres.mp4", "audio.mp3", "youtube", "chan", "title", range_duration=900.0,
    transcribe=False, thinking_level=None, attempt=2,
  )
  assert gemini_calls == []  # les 2 tranches ont été réutilisées depuis le cache


async def test_chunked_mode_inserts_one_gemini_run_per_chunk_and_tags_moments(env, monkeypatch):
  """Chaque tranche doit rester une ligne distincte dans gemini_runs (brief
  point 1, jamais regroupées), et chaque moment fusionné doit porter le
  run_id de SA tranche d'origine (pas un seul partagé pour tout le lot)."""
  _seed_source(transcribe=False)
  monkeypatch.setattr(clipper_pipeline, "CLIPPER_ANALYSIS_MODE", "chunked")

  chunk_a = dict(GOOD_CONTENT, score=70)
  chunk_b = dict(GOOD_CONTENT, score=90, segments=[{"start": 5.0, "end": 9.0, "start_visual": "sv", "end_visual": "ev"}])

  async def fake_chunked(*a, **kw):
    # Appelle réellement les callbacks fournis (brief phase A, résistance,
    # suite, 2026-11-18, point 1) — persistance par tranche, pas en lot :
    # exercice la vraie interaction clipper_pipeline <-> clipper_store, pas
    # seulement un contrat de retour figé.
    on_start, on_done = kw["on_chunk_start"], kw["on_chunk_done"]
    results = []
    for idx, (content, in_tok, out_tok, raw_text, start, end) in enumerate([
      (chunk_a, 10, 5, "raw-0", 0.0, 30.0),
      (chunk_b, 20, 7, "raw-1", 30.0, 60.0),
    ]):
      run_id = await on_start(idx, start, end)
      await on_done(run_id, raw_text, [content], in_tok, out_tok, 0)
      results.append({
        "chunk_index": idx, "chunk_start": start, "chunk_end": end,
        "contents": [content], "input_tokens": in_tok, "output_tokens": out_tok, "thinking_tokens": 0,
        "raw_text": raw_text, "run_id": run_id,
      })
    return [chunk_a, chunk_b], 30, 12, 0, results
  monkeypatch.setattr(clipper_pipeline.clipper_chunking, "detect_contents_chunked", fake_chunked)
  monkeypatch.setattr(clipper_pipeline.ffmpeg, "detect_silences", _async_value([]))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=False)

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert len(env["gemini_runs"]) == 2  # une ligne par tranche, jamais regroupées
  assert len(env["insert_moments"]) == 1
  inserted = env["insert_moments"][0][1]
  assert len(inserted) == 2
  # Chaque moment porte le run_id de SA tranche — deux valeurs distinctes.
  run_ids = {c["gemini_run_id"] for c in inserted}
  assert len(run_ids) == 2
  assert stored["gemini_input_tokens"] == 30  # sommé sur les deux tranches
  assert stored["gemini_output_tokens"] == 12


# ── Disjoncteur Pi/proxy (brief phase B, tâche 2, 2026-11-18) ──────────────

async def test_circuit_breaker_open_requeues_without_touching_source_status(env, monkeypatch):
  """Une plateforme proxyée (YouTube) avec le disjoncteur Pi ouvert ne doit
  même pas commencer à télécharger — remise en file sans tentative
  consommée, JAMAIS traduite en échec de source (brief phase B, tâche 2).

  YTDLP_PROXY_PLATFORMS est explicitement forcé ici : en dev, .env le
  désactive volontairement (valeur vide, voir docker-compose.yml), ce test
  ne doit pas dépendre de cette config locale."""
  monkeypatch.setattr(clipper_pipeline, "YTDLP_PROXY_PLATFORMS", {"youtube"})
  _seed_source(platform="youtube")
  lease = task_queue.TaskLease("s1", "worker-a", 1)
  monkeypatch.setattr(clipper_pipeline.task_queue, "circuit_breaker_may_proceed", _async_value(False))

  with pytest.raises(task_queue.TaskRequeueWithoutAttempt):
    await clipper_pipeline.run_analysis(
      "s1", "u1", "https://youtube.com/watch?v=x", "youtube", 0.0, 60.0, "chan", "title", lease=lease,
    )

  stored = clipper_store.get_source("s1")
  assert stored["status"] != clipper_store.FAILED
  assert stored["error"] is None


async def test_circuit_breaker_not_consulted_without_a_lease(env, monkeypatch):
  """Hors contexte de file (lease=None — usage direct/tests) : jamais de
  consultation du disjoncteur, comportement inchangé (brief phase B, tâche
  2 — ce check n'a de sens que pour une tâche de la file, seule capable
  d'être remise en file sans tentative via requeue_without_consuming_attempt).
  run_analysis absorbe elle-même toute exception de pipeline (-> source
  FAILED, jamais relevée), donc on vérifie l'ordre des appels plutôt qu'une
  exception propagée."""
  monkeypatch.setattr(clipper_pipeline, "YTDLP_PROXY_PLATFORMS", {"youtube"})
  _seed_source(platform="youtube")
  may_proceed_calls, download_calls = [], []

  async def fake_may_proceed(*a, **kw):
    may_proceed_calls.append(1)
    return False

  async def fake_start_youtube(*a, **kw):
    download_calls.append(1)
    raise RuntimeError("sans rapport avec le disjoncteur — juste pour arrêter le pipeline ici")

  monkeypatch.setattr(clipper_pipeline.task_queue, "circuit_breaker_may_proceed", fake_may_proceed)
  monkeypatch.setattr(clipper_pipeline, "_start_youtube_variant_downloads", fake_start_youtube)

  await clipper_pipeline.run_analysis(
    "s1", "u1", "https://youtube.com/watch?v=x", "youtube", 0.0, 60.0, "chan", "title",
  )

  assert may_proceed_calls == []  # jamais consulté : pas de lease
  assert download_calls == [1]   # on a bien atteint le téléchargement (la garde ne bloque pas à tort)


async def test_circuit_breaker_not_consulted_when_download_already_valid(env, monkeypatch):
  """Une reprise dont le téléchargement est déjà valide ne doit jamais
  consulter le disjoncteur — sinon une reprise sur les étapes suivantes
  (thumbnails/verify) serait bloquée à tort par un disjoncteur qui ne
  concerne plus cette tâche (brief phase B, tâche 2).

  YTDLP_PROXY_PLATFORMS forcé à inclure "youtube" (voir commentaire du test
  ci-dessus) : sinon ce test passerait aussi si le garde-fou download_
  already_valid ne faisait RIEN, pour la mauvaise raison (plateforme pas
  proxyée dans cet environnement, pas parce que le téléchargement est
  déjà valide)."""
  monkeypatch.setattr(clipper_pipeline, "YTDLP_PROXY_PLATFORMS", {"youtube"})
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate", "proxy_720p"):
    steps[s] = _done_step()
  _seed_source(
    platform="youtube", status=clipper_store.FAILED, steps=steps,
    proxy_path="proxy.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=200, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )
  calls = []

  async def fake_may_proceed(*a, **kw):
    calls.append(1)
    return False
  monkeypatch.setattr(clipper_pipeline.task_queue, "circuit_breaker_may_proceed", fake_may_proceed)

  plan = await clipper_pipeline.prepare_retry("s1", "u1", None, False)
  lease = task_queue.TaskLease("s1", "worker-a", 1)
  await clipper_pipeline.run_analysis(**{**plan["run_kwargs"], "lease": lease})

  assert calls == []
  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED


def _recording_async(log: list, return_value=None):
  """Petite doublure qui note chaque appel (ses args) puis renvoie
  `return_value` — pour vérifier NI SEULEMENT le résultat mais aussi si
  (et avec quoi) une fonction a été appelée."""
  async def f(*args, **kwargs):
    log.append(args)
    return return_value
  return f


async def test_record_pi_download_outcome_ignores_non_proxied_downloads(monkeypatch):
  failures = []
  monkeypatch.setattr(clipper_pipeline.task_queue, "circuit_breaker_record_failure", _recording_async(failures))

  await clipper_pipeline._record_pi_download_outcome(apply_proxy=False, ok=False, error_message="403 Forbidden")

  assert failures == []  # ce téléchargement ne passait pas par le proxy : rien à voir avec le Pi


@pytest.mark.parametrize("message,expect_failure_recorded", [
  ("HTTP Error 403: Forbidden", True),
  ("HTTP Error 429: Too Many Requests", True),
  ("Connection refused", True),
  ("SOCKS5 proxy timeout", True),
  ("moov atom not found", False),  # fichier corrompu, pas un souci Pi/proxy
  ("Unsupported URL", False),      # ne concerne pas le proxy
])
async def test_record_pi_download_outcome_classifies_pi_connectivity_errors(monkeypatch, message, expect_failure_recorded):
  failures = []
  monkeypatch.setattr(
    clipper_pipeline.task_queue, "circuit_breaker_record_failure",
    _recording_async(failures, return_value={"just_opened": False}),
  )

  await clipper_pipeline._record_pi_download_outcome(apply_proxy=True, ok=False, error_message=message)

  assert bool(failures) == expect_failure_recorded


async def test_record_pi_download_outcome_records_success_when_proxied_and_ok(monkeypatch):
  successes = []
  monkeypatch.setattr(clipper_pipeline.task_queue, "circuit_breaker_record_success", _recording_async(successes))

  await clipper_pipeline._record_pi_download_outcome(apply_proxy=True, ok=True)

  assert successes == [(task_queue.RESOURCE_PI_DOWNLOAD,)]


async def test_record_pi_download_outcome_alerts_admin_once_when_breaker_just_opens(monkeypatch):
  """Un seul mail admin à l'OUVERTURE (brief phase B, tâche 2) — la
  déduplication elle-même est testée dans test_task_queue.py ; ici on
  vérifie seulement que le mail est déclenché quand `just_opened` est True,
  et pas sinon."""
  monkeypatch.setattr(
    clipper_pipeline.task_queue, "circuit_breaker_record_failure", _async_value({"just_opened": True}),
  )
  monkeypatch.setattr(clipper_pipeline.task_queue, "circuit_breaker_should_alert", _async_value(True))
  alerts = []
  monkeypatch.setattr(clipper_pipeline, "send_pi_circuit_breaker_alert", _recording_async(alerts))

  await clipper_pipeline._record_pi_download_outcome(apply_proxy=True, ok=False, error_message="HTTP Error 403")

  assert len(alerts) == 1


async def test_record_pi_download_outcome_sends_no_alert_when_not_just_opened(monkeypatch):
  monkeypatch.setattr(
    clipper_pipeline.task_queue, "circuit_breaker_record_failure", _async_value({"just_opened": False}),
  )
  alerts = []
  monkeypatch.setattr(clipper_pipeline, "send_pi_circuit_breaker_alert", _recording_async(alerts))

  await clipper_pipeline._record_pi_download_outcome(apply_proxy=True, ok=False, error_message="HTTP Error 403")

  assert alerts == []


# ── Argent et erreurs (brief phase B, tâche 3, 2026-11-18) ──────────────────

async def test_gemini_billing_exhausted_activates_kill_switch_and_alerts(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(
    clipper_pipeline.gemini_clipper, "detect_contents",
    _async_raise(ClipperError(
      "PROVIDER_BILLING_EXHAUSTED", "Solde Gemini épuisé.", is_payment_exhausted=True,
    )),
  )
  activated = []
  monkeypatch.setattr(clipper_pipeline.clipper_store, "db_activate_billing_kill_switch", _recording_async(activated))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=False)

  assert len(activated) == 1
  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.FAILED
  assert stored["error_code"] == "PROVIDER_BILLING_EXHAUSTED"
  # 2 mails : l'alerte admin (solde épuisé) + l'échec final habituel envoyé
  # à l'utilisateur (attempt=max_attempts=1 par défaut -> échec définitif).
  assert len(env["emails"]) == 2


async def test_whisper_billing_exhausted_also_activates_kill_switch(env, monkeypatch):
  """Le disjoncteur de facturation n'est pas spécifique à Gemini — Whisper
  (OpenAI) épuisé doit déclencher exactement le même traitement (brief
  phase B, tâche 3, 2026-11-18)."""
  _seed_source()
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([dict(GOOD_CONTENT)], 10, 20, 0, "{}")))
  monkeypatch.setattr(
    clipper_pipeline.transcribe_service, "transcribe_words",
    _async_raise(ClipperError("PROVIDER_BILLING_EXHAUSTED", "Solde OpenAI épuisé.", is_payment_exhausted=True)),
  )
  activated = []
  monkeypatch.setattr(clipper_pipeline.clipper_store, "db_activate_billing_kill_switch", _recording_async(activated))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=True)

  assert len(activated) == 1
  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.FAILED
  assert stored["error_code"] == "PROVIDER_BILLING_EXHAUSTED"


async def test_successful_analysis_logs_its_real_cost_to_the_global_ledger(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([dict(GOOD_CONTENT)], 1_000_000, 0, 0, "{}")))
  monkeypatch.setattr(clipper_pipeline.transcribe_service, "transcribe_words", _async_value([]))
  logged = []
  monkeypatch.setattr(clipper_pipeline.clipper_store, "db_log_global_cost", _recording_async(logged))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=False)

  gemini_whisper_calls = [c for c in logged if c[0] == "gemini_whisper"]
  assert len(gemini_whisper_calls) == 1
  assert gemini_whisper_calls[0][1] > 0  # un vrai coût > 0, pas une valeur bouchon


async def test_verify_cost_is_logged_separately_from_gemini_whisper(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([dict(GOOD_CONTENT)], 10, 20, 0, "{}")))
  monkeypatch.setattr(clipper_pipeline.transcribe_service, "transcribe_words", _async_value([]))
  monkeypatch.setattr(
    clipper_pipeline.gemini_verify, "verify_content",
    _async_value({
      "match": True, "worth_a_clip": True, "what_happens": "rien",
      "corrected_title": None, "corrected_hook": None, "corrected_description": None,
      "input_tokens": 500_000, "output_tokens": 0, "thinking_tokens": 0,
    }),
  )
  # Indépendant des prix verify réellement configurés dans cet environnement
  # (peuvent être à 0 en dev) — seul le CÂBLAGE (verify loggé séparément,
  # avec les bons tokens) est sous test ici, pas le calcul de pricing.py lui
  # -même (déjà testé par ailleurs).
  async def fake_estimate_verify_cost(i, o, t):
    return 0.05 if i == 500_000 else 0.0
  monkeypatch.setattr(clipper_pipeline, "estimate_verify_cost", fake_estimate_verify_cost)
  logged = []
  monkeypatch.setattr(clipper_pipeline.clipper_store, "db_log_global_cost", _recording_async(logged))

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=False)

  verify_calls = [c for c in logged if c[0] == "verify"]
  assert len(verify_calls) == 1
  assert verify_calls[0][1] == pytest.approx(0.05)


async def test_prepare_retry_blocked_by_launch_gate_when_new_cost_may_be_incurred(env, monkeypatch):
  """Un /retry force=true sur gemini/whisper peut réellement coûter — bloqué
  par le même garde-fou que la création (brief phase B, tâche 3). La source
  ne doit PAS être laissée en 'analyzing' (refusée AVANT toute écriture)."""
  _seed_source(status=clipper_store.ANALYZED)

  async def fail_launch(*a, **kw):
    raise ClipperError("BUDGET_CAP_REACHED", "Plafond atteint.")
  monkeypatch.setattr(clipper_pipeline.budget, "assert_launch_allowed", fail_launch)

  with pytest.raises(ClipperError) as exc_info:
    await clipper_pipeline.prepare_retry("s1", "u1", ["gemini"], True)

  assert exc_info.value.code == "BUDGET_CAP_REACHED"
  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED  # jamais passée à 'analyzing'


async def test_prepare_retry_not_blocked_when_no_new_cost_may_be_incurred(env, monkeypatch):
  """Un retry qui ne touche que thumbnails/verify (déjà billées, pas de
  nouveau coût) ne doit jamais consulter le garde-fou argent (brief phase B,
  tâche 3) — sinon un disjoncteur ouvert bloquerait aussi des retries
  totalement gratuits."""
  steps = {s: clipper_store._blank_step() for s in clipper_store.ALL_STEPS}
  for s in ("download", "lowres_audio", "gemini", "whisper", "recalibrate"):
    steps[s] = _done_step()
  _seed_source(
    status=clipper_store.FAILED, steps=steps,
    raw_path="raw.mp4", lowres_path="lowres.mp4", audio_path="audio.mp3",
    gemini_contents_raw=[dict(GOOD_CONTENT)],
    gemini_input_tokens=100, gemini_output_tokens=200, gemini_thinking_tokens=10,
    transcript_words_raw=[{"word": "hi", "start": 1.0, "end": 1.2}],
  )
  calls = []

  async def fail_launch(*a, **kw):
    calls.append(1)
    raise ClipperError("BUDGET_CAP_REACHED", "Plafond atteint.")
  monkeypatch.setattr(clipper_pipeline.budget, "assert_launch_allowed", fail_launch)

  plan = await clipper_pipeline.prepare_retry("s1", "u1", None, False)

  assert calls == []
  assert plan["new_cost_may_be_incurred"] is False


# ── Stockage : fin d'analyse et dossier temporaire ──────────────────────────

async def test_finished_analysis_drops_the_360p_and_starts_the_48_hour_clock(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline.gemini_clipper, "detect_contents", _async_value(([dict(GOOD_CONTENT)], 10, 20, 0, "{}")))
  monkeypatch.setattr(clipper_pipeline.transcribe_service, "transcribe_words", _async_value([]))
  deleted = []
  monkeypatch.setattr(clipper_pipeline.fsops, "delete_quietly", lambda path, reason: deleted.append((path, reason)) or 0)

  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title", transcribe=False)

  stored = clipper_store.get_source("s1")
  assert stored["status"] == clipper_store.ANALYZED
  assert stored["last_accessed_at"] is not None and stored["lowres_path"] is None
  assert any(p == paths.lowres_path("s1") and "360p" in r for p, r in deleted)
  assert any(p == paths.tmp_dir("s1") for p, _ in deleted)          # dossier temporaire supprimé (sans bail : clé = source)


async def test_temporary_folder_is_removed_even_when_the_analysis_fails(env, monkeypatch):
  _seed_source()
  monkeypatch.setattr(clipper_pipeline, "_download_range", _async_raise(ClipperError("SOURCE_UNSUPPORTED", "nope")))
  deleted = []
  monkeypatch.setattr(clipper_pipeline.fsops, "delete_quietly", lambda path, reason: deleted.append(path) or 0)
  await clipper_pipeline.run_analysis("s1", "u1", "https://x", "twitch", 0.0, 60.0, "chan", "title")
  assert paths.tmp_dir("s1") in deleted
