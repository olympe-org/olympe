"""clipper_extract_transcribe.py — transcription Whisper par extrait
sélectionné (brief phase C, tâche 5, 2026-11-18). Toute ressource externe
(ffmpeg, Whisper/OpenAI, DB) est mockée — RIEN de réel ici (règle absolue :
jamais d'appel payant en test)."""
import pytest

from app import clipper_store, task_queue
from app.services import clipper_extract_transcribe as cet
from app.services.clipper_errors import ClipperError

pytestmark = pytest.mark.asyncio


def _async_value(value):
  async def f(*a, **kw):
    return value
  return f


def _async_raise(exc):
  async def f(*a, **kw):
    raise exc
  return f


MOMENT = {
  "moment_id": "m1", "start_seconds": 120.0, "end_seconds": 135.0,
  "source_id": "s1", "user_id": "u1", "purged_at": None,
  "proxy_path": "/x/proxy.mp4", "audio_path": "/x/audio.mp3",
  "requested_start_seconds": 100.0, "audio_language_used": "fr",
}

WORDS_RELATIVE = [{"word": "salut", "start": 1.0, "end": 1.4}]


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", _async_value(dict(MOMENT)))
  monkeypatch.setattr(clipper_store, "db_get_extract_transcript", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_create_extract_transcript_pending", _async_value("rec1"))
  monkeypatch.setattr(clipper_store, "db_finish_extract_transcript", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_fail_extract_transcript", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_log_global_cost", _async_value(None))
  monkeypatch.setattr(clipper_store, "db_activate_billing_kill_switch", _async_value(None))
  monkeypatch.setattr(clipper_store, "gemini_alert_already_sent", _async_value(False))
  monkeypatch.setattr(clipper_store, "set_gemini_alert_sent", _async_value(None))
  monkeypatch.setattr(cet.budget, "send_gemini_quota_alert", _async_value(None))

  monkeypatch.setattr(cet.os.path, "exists", lambda p: True)  # tous les chemins "existent"
  monkeypatch.setattr(cet.ffmpeg, "ensure_valid_media", _async_value(None))
  monkeypatch.setattr(cet.ffmpeg, "extract_audio_segment_mono", _async_value("/tmp/segment.mp3"))
  monkeypatch.setattr(cet.transcribe_service, "transcribe_words", _async_value(list(WORDS_RELATIVE)))


# ── Chemin heureux ───────────────────────────────────────────────────────────

async def test_transcribes_and_recalibrates_words_to_source_absolute_timeline(monkeypatch):
  finished = []
  monkeypatch.setattr(clipper_store, "db_finish_extract_transcript", lambda *a, **kw: finished.append(a) or _async_value(None)())

  await cet.transcribe_extract("m1")

  assert len(finished) == 1
  record_id, words, minutes, cost = finished[0]
  assert record_id == "rec1"
  # mot à 1.0s dans l'extrait -> moment.start_seconds (120.0) + 1.0 = 121.0
  assert words == [{"word": "salut", "start": 121.0, "end": 121.4}]
  assert minutes == pytest.approx((135.0 - 120.0) / 60)


async def test_passes_the_correct_file_relative_range_to_ffmpeg(monkeypatch):
  calls = []
  async def fake_extract(job_id, source, start, end, output_path):
    calls.append((source, start, end))
    return output_path
  monkeypatch.setattr(cet.ffmpeg, "extract_audio_segment_mono", fake_extract)

  await cet.transcribe_extract("m1")

  assert len(calls) == 1
  source, start, end = calls[0]
  # moment [120, 135] - requested_start (100) = fichier-relatif [20, 35]
  assert (start, end) == (20.0, 35.0)


async def test_prefers_audio_path_over_lowres_and_raw(monkeypatch):
  calls = []
  async def fake_extract(job_id, source, start, end, output_path):
    calls.append(source)
    return output_path
  monkeypatch.setattr(cet.ffmpeg, "extract_audio_segment_mono", fake_extract)

  await cet.transcribe_extract("m1")

  assert calls == ["/x/audio.mp3"]


async def test_falls_back_to_proxy_when_audio_path_missing(monkeypatch):
  moment = dict(MOMENT, audio_path=None)
  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", _async_value(moment))
  calls = []
  async def fake_extract(job_id, source, start, end, output_path):
    calls.append(source)
    return output_path
  monkeypatch.setattr(cet.ffmpeg, "extract_audio_segment_mono", fake_extract)

  await cet.transcribe_extract("m1")

  assert calls == ["/x/proxy.mp4"]


async def test_language_hint_passed_to_whisper_is_the_original_audio_language(monkeypatch):
  seen = []
  async def fake_transcribe(audio_path, language=None):
    seen.append(language)
    return list(WORDS_RELATIVE)
  monkeypatch.setattr(cet.transcribe_service, "transcribe_words", fake_transcribe)

  await cet.transcribe_extract("m1")

  assert seen == ["fr"]


# ── Cache exact (jamais retranscrit) ────────────────────────────────────────

async def test_returns_cached_done_transcript_without_calling_whisper(monkeypatch):
  cached = {"id": "rec0", "status": "done", "words": [{"word": "déjà", "start": 120.0, "end": 120.3}]}
  monkeypatch.setattr(clipper_store, "db_get_extract_transcript", _async_value(cached))
  whisper_calls = []
  monkeypatch.setattr(cet.transcribe_service, "transcribe_words", lambda *a, **kw: whisper_calls.append(1) or _async_value([])())

  result = await cet.transcribe_extract("m1")

  assert result == cached
  assert whisper_calls == []


async def test_pending_or_failed_cache_entry_is_retried_not_skipped(monkeypatch):
  monkeypatch.setattr(clipper_store, "db_get_extract_transcript", _async_value({"id": "rec-failed", "status": "failed"}))
  finished = []
  monkeypatch.setattr(clipper_store, "db_finish_extract_transcript", lambda *a, **kw: finished.append(a[0]) or _async_value(None)())

  await cet.transcribe_extract("m1")

  assert finished == ["rec-failed"]  # réutilise la MÊME ligne, pas une nouvelle


# ── Refus explicites ─────────────────────────────────────────────────────────

async def test_expired_source_downloads_only_the_audio_segment_instead_of_failing(monkeypatch):
  """Fichiers expirés (purged_at posé, plus de chemin en base) : plus d'échec —
  seul le segment audio utile est téléchargé (quelques Mo), jamais la vidéo,
  jamais d'attente d'une restauration."""
  moment = dict(MOMENT, purged_at="2026-01-01", audio_path=None, proxy_path=None,
                url="https://youtu.be/x", source_webpage_url="https://www.youtube.com/watch?v=x", platform="youtube")
  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", _async_value(moment))
  downloads, extractions = [], []

  async def fake_download(process_key, url, platform, start, end, out_dir, audio_language=None, lease=None):
    downloads.append((url, platform, start, end, audio_language))
    return "/tmp/segment-downloaded.mp3"
  monkeypatch.setattr(cet.source_audio, "download_audio_segment", fake_download)
  monkeypatch.setattr(cet.ffmpeg, "extract_audio_segment_mono", lambda *a, **kw: extractions.append(a) or _async_value(None)())
  seen = []
  async def fake_transcribe(audio_path, language=None):
    seen.append(audio_path)
    return list(WORDS_RELATIVE)
  monkeypatch.setattr(cet.transcribe_service, "transcribe_words", fake_transcribe)

  await cet.transcribe_extract("m1")

  assert downloads == [("https://www.youtube.com/watch?v=x", "youtube", 120.0, 135.0, "fr")]  # bornes ABSOLUES de la vidéo source
  assert extractions == []                                  # aucun fichier local à découper
  assert seen == ["/tmp/segment-downloaded.mp3"]


async def test_unknown_moment_is_refused(monkeypatch):
  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", _async_value(None))

  with pytest.raises(ClipperError):
    await cet.transcribe_extract("missing")


async def test_always_transcribes_in_the_original_language_with_a_null_cache_language(monkeypatch):
  """Phase M3 : la langue des sous-titres n'est plus un paramètre de la
  transcription (traduction séparée, montage/translations.py) — Whisper
  reçoit toujours la langue audio d'origine, clé de cache langue = NULL."""
  languages, cache_keys = [], []
  monkeypatch.setattr(cet.transcribe_service, "transcribe_words",
                      lambda *a, **kw: languages.append(kw.get("language")) or _async_value(list(WORDS_RELATIVE))())
  original_lookup = clipper_store.db_get_extract_transcript

  async def spy_lookup(moment_id, start, end, language, model):
    cache_keys.append(language)
    return await original_lookup(moment_id, start, end, language, model)
  monkeypatch.setattr(clipper_store, "db_get_extract_transcript", spy_lookup)

  await cet.transcribe_extract("m1")

  assert languages == ["fr"]
  assert set(cache_keys) == {None}


async def test_explicit_bounds_override_the_moment_bounds(monkeypatch):
  pending = []
  monkeypatch.setattr(clipper_store, "db_create_extract_transcript_pending",
                      lambda *a: pending.append(a) or _async_value("rec-1")())

  await cet.transcribe_extract("m1", start=101.0, end=104.5)

  assert pending[0][1:3] == (101.0, 104.5)


async def test_audio_segment_download_failure_fails_the_record_with_its_own_code(monkeypatch):
  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", _async_value(
    dict(MOMENT, audio_path=None, proxy_path=None, url="https://youtu.be/x", platform="youtube")))
  failed = []
  monkeypatch.setattr(clipper_store, "db_fail_extract_transcript", lambda *a, **kw: failed.append(a) or _async_value(None)())
  monkeypatch.setattr(cet.source_audio, "download_audio_segment",
                      _async_raise(ClipperError("PLATFORM_BLOCKED", "Plateforme bloquée")))

  with pytest.raises(ClipperError) as exc_info:
    await cet.transcribe_extract("m1")

  assert exc_info.value.code == "PLATFORM_BLOCKED"
  assert len(failed) == 1


async def test_every_transcription_counts_as_an_access_to_the_source(monkeypatch, touched):
  await cet.transcribe_extract("m1")
  assert touched["sources"] == ["s1"]


# ── Échecs / disjoncteur de facturation ─────────────────────────────────────

async def test_whisper_failure_persists_the_error_on_the_same_record(monkeypatch):
  monkeypatch.setattr(cet.transcribe_service, "transcribe_words", _async_raise(ClipperError("AI_UNAVAILABLE", "boom")))
  failed = []
  monkeypatch.setattr(clipper_store, "db_fail_extract_transcript", lambda *a, **kw: failed.append(a) or _async_value(None)())

  with pytest.raises(ClipperError):
    await cet.transcribe_extract("m1")

  assert failed == [("rec1", "boom", "AI_UNAVAILABLE")]


async def test_billing_exhausted_activates_the_shared_kill_switch(monkeypatch):
  monkeypatch.setattr(
    cet.transcribe_service, "transcribe_words",
    _async_raise(ClipperError("PROVIDER_BILLING_EXHAUSTED", "Solde épuisé.", is_payment_exhausted=True)),
  )
  activated = []
  monkeypatch.setattr(clipper_store, "db_activate_billing_kill_switch", lambda *a, **kw: activated.append(a) or _async_value(None)())

  with pytest.raises(ClipperError):
    await cet.transcribe_extract("m1")

  assert len(activated) == 1


# ── Créneau de ressource "transcription" (brief phase B, tâche 2) ─────────

async def test_acquires_the_transcription_resource_slot_when_run_from_a_queue_lease(monkeypatch):
  lease = task_queue.TaskLease("t1", "worker-a", 1)
  slot_calls = []

  class _FakeSlotCtx:
    async def __aenter__(self):
      slot_calls.append("enter")
    async def __aexit__(self, *a):
      slot_calls.append("exit")
      return False

  monkeypatch.setattr(task_queue, "resource_slot", lambda resource, lease, retry: _FakeSlotCtx())

  await cet.transcribe_extract("m1", lease=lease)

  assert slot_calls == ["enter", "exit"]


async def test_no_resource_slot_consulted_without_a_lease(monkeypatch):
  calls = []
  monkeypatch.setattr(task_queue, "resource_slot", lambda *a, **kw: calls.append(1))

  await cet.transcribe_extract("m1")  # lease=None par défaut

  assert calls == []
