"""Régression du rendu 801561b9 (2026-11-19) : moment en anglais, sous-titres
fr, bornes de scène à plus de 3 décimales (849.017233 → 894.517233).

Les colonnes start/end_seconds sont NUMERIC(.., 3) : la ligne stockée vaut
849.017, la recherche par égalité exacte de 849.017233 ne la retrouvait jamais.
Conséquences : Whisper refacturé à chaque tentative (3 fois), puis
AttributeError ('NoneType'.get) sur la relecture, classé INTERNAL et retenté.

Tout est simulé (Whisper, traduction, base) : aucun appel payant. Le faux
magasin reproduit l'arrondi NUMERIC(.., 3) et l'égalité exacte de la base."""
import asyncio
import os
import re
import subprocess
import uuid
from decimal import ROUND_HALF_UP, Decimal

import pytest

from app import clipper_store
from app.config import MONTAGE_FONTS_DIR
from app.montage import subtitles as subtitles_module
from app.montage import translations
from app.montage.limits import SceneLimits
from app.montage.media import clip_media, probe
from app.montage.planner import build_plan
from app.montage.presets import get_preset, scene_from_preset
from app.montage.renderer import render_video
from app.montage.scene import MomentSource
from app.montage.validation import parse_scene
from app.montage.variables import ClipVariables
from app.services import clipper_extract_transcribe as extract_module
from app.services import translate as translate_service
from app.services.clipper_errors import ClipperError, error_kind_for_code

pytestmark = pytest.mark.asyncio

MOMENT_ID = "5a3aefc9-f954-4858-8442-b3c8417c9a21"
START, END = 849.017233, 894.517233  # bornes réelles de la scène
LEASE = None
FRENCH = {"Hello world.": "Bonjour le monde.", "How are you": "Comment ça va"}


def _milli(value) -> Decimal:
  return Decimal(str(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


class FakeDatabase:
  """orphee_clipper_extract_transcripts + traductions + journal des coûts."""

  def __init__(self):
    self.rows, self.translations, self.costs = {}, {}, []
    self.whisper_calls, self.translate_calls = 0, 0

  async def get(self, moment_id, start, end, language, model):
    key = (moment_id, Decimal(str(start)), Decimal(str(end)), language or "", model)  # égalité exacte, comme SQL
    return next((r for r in self.rows.values() if r["key"] == key), None)

  async def create_pending(self, moment_id, start, end, language, model):
    key = (moment_id, _milli(start), _milli(end), language or "", model)  # NUMERIC(.., 3) arrondit à l'insertion
    existing = next((r for r in self.rows.values() if r["key"] == key), None)
    if existing:
      return existing["id"]
    row = {"id": str(uuid.uuid4()), "key": key, "status": "pending", "words": None}
    self.rows[row["id"]] = row
    return row["id"]

  async def finish(self, record_id, words, minutes, cost):
    self.rows[record_id].update(status="done", words=words)


@pytest.fixture
def db(monkeypatch, tmp_path):
  database = FakeDatabase()
  source_file = tmp_path / "audio.mp3"
  source_file.write_bytes(b"x")
  moment = {"source_id": "s1", "purged_at": None, "audio_language_used": "en", "start_seconds": 849.0, "end_seconds": 895.0,
            "requested_start_seconds": 0.0, "audio_path": str(source_file)}

  async def fake_moment(moment_id):
    return moment

  async def noop(*a, **kw):
    return None

  async def whisper(audio_path, language=None):
    database.whisper_calls += 1
    return [{"word": " Hello", "start": 0.0, "end": 0.4}, {"word": " world.", "start": 0.4, "end": 0.9},
            {"word": " How", "start": 1.2, "end": 1.4}, {"word": " are", "start": 1.4, "end": 1.6}, {"word": " you", "start": 1.6, "end": 1.9}]

  async def log_cost(source, amount):
    database.costs.append((source, amount))

  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", fake_moment)
  monkeypatch.setattr(clipper_store, "db_get_extract_transcript", database.get)
  monkeypatch.setattr(clipper_store, "db_create_extract_transcript_pending", database.create_pending)
  monkeypatch.setattr(clipper_store, "db_finish_extract_transcript", database.finish)
  monkeypatch.setattr(clipper_store, "db_fail_extract_transcript", noop)
  monkeypatch.setattr(clipper_store, "db_log_global_cost", log_cost)
  monkeypatch.setattr(extract_module.ffmpeg, "ensure_valid_media", noop)
  monkeypatch.setattr(extract_module.ffmpeg, "extract_audio_segment_mono", noop)
  monkeypatch.setattr(extract_module.transcribe_service, "transcribe_words", whisper)

  async def get_translation(transcript_id, language, model):
    return database.translations.get((transcript_id, language, model))

  async def create_translation(transcript_id, language, model):
    return (transcript_id, language, model)

  async def finish_translation(key, phrases, *a):
    database.translations[key] = {"status": "done", "phrases": phrases}

  async def translate(texts, source, target):
    database.translate_calls += 1
    return translate_service.TranslationResult([FRENCH[t] for t in texts], "flash-lite", 100, 50, 0)

  async def effective(key, fallback, as_of=None):
    return "flash-lite" if key == "gemini_translate_model" else fallback

  monkeypatch.setattr(translations.admin_settings, "get_effective", effective)
  monkeypatch.setattr(translations.budget, "assert_ai_spend_allowed", noop)
  monkeypatch.setattr(translations.translation_store, "db_get_extract_translation", get_translation)
  monkeypatch.setattr(translations.translation_store, "db_create_extract_translation_pending", create_translation)
  monkeypatch.setattr(translations.translation_store, "db_finish_extract_translation", finish_translation)
  monkeypatch.setattr(translations.translation_store, "db_fail_extract_translation", noop)
  monkeypatch.setattr(translations, "translate_texts", translate)
  monkeypatch.setattr(translations, "estimate_translate_cost", lambda *a: asyncio.sleep(0, 0.0002))
  return database


def _scene(start=START, end=END):
  preset = get_preset("clipper_video")
  return scene_from_preset(preset, [MomentSource(moment_id=MOMENT_ID, start=start, end=end)])


async def test_three_attempts_pay_whisper_and_translation_only_once(db, tmp_path):
  scene = _scene()
  for attempt in range(3):  # les 3 tentatives du rendu 801561b9
    path = await subtitles_module.build_subtitles_file(scene, {0: "en"}, str(tmp_path / f"a{attempt}"), LEASE) \
      if os.makedirs(tmp_path / f"a{attempt}") is None else None
    assert path and os.path.isfile(path)
  assert db.whisper_calls == 1
  assert db.translate_calls == 1
  assert [source for source, _ in db.costs].count("whisper_extract") == 1
  assert [source for source, _ in db.costs].count("translate") == 1


async def test_the_stored_row_is_found_again_with_unrounded_scene_bounds(db):
  record = await extract_module.transcribe_extract(MOMENT_ID, START, END)
  assert record["status"] == "done" and len(record["words"]) == 5
  assert record["key"][1:3] == (Decimal("849.017"), Decimal("894.517"))  # une seule ligne, à la milliseconde
  await extract_module.transcribe_extract(MOMENT_ID, START, END)
  assert db.whisper_calls == 1 and len(db.rows) == 1


async def test_ass_has_the_french_translation_at_absolute_scene_times(db, tmp_path):
  path = await subtitles_module.build_subtitles_file(_scene(), {0: "en"}, str(tmp_path), LEASE)
  content = open(path, encoding="utf-8").read()
  text = re.sub(r"\{[^}]*\}", "", content)  # sans balises \k : les mots d'une piste traduite ont des temps approximés
  assert "Bonjour le monde." in text and "Comment ça va" in text
  assert "0:00:00.00" in content and "0:00:01.20" in content  # le 1er mot (à la borne exacte) n'est pas filtré
  assert "Dialogue:" in content


async def test_unexpected_failure_is_a_permanent_subtitles_error_not_internal(db, tmp_path, monkeypatch):
  async def broken(*a, **kw):
    return None  # relecture qui ne trouve rien après l'écriture : l'ancien AttributeError
  monkeypatch.setattr(subtitles_module, "transcribe_extract", broken)
  with pytest.raises(ClipperError) as error:
    await subtitles_module.build_subtitles_file(_scene(), {0: "en"}, str(tmp_path), LEASE)
  assert error.value.code == "SUBTITLES_FAILED"
  assert error.value.message == "La préparation des sous-titres a échoué."
  assert "sous-titres" in error.value.action
  assert error_kind_for_code("SUBTITLES_FAILED") == "permanent"


async def test_service_errors_keep_their_own_code_and_are_not_masked(db, tmp_path, monkeypatch):
  async def unavailable(*a, **kw):
    raise ClipperError("AI_UNAVAILABLE", "Service IA surchargé")
  monkeypatch.setattr(subtitles_module, "transcribe_extract", unavailable)
  with pytest.raises(ClipperError) as error:
    await subtitles_module.build_subtitles_file(_scene(), {0: "en"}, str(tmp_path), LEASE)
  assert error.value.code == "AI_UNAVAILABLE" and error_kind_for_code("AI_UNAVAILABLE") == "transient"


async def test_real_render_burns_the_translated_subtitles(db, tmp_path):
  """Même scène (bornes à 6 décimales, preset clipper_video, sous-titres fr) jusqu'au MP4, ffmpeg réel."""
  source = str(tmp_path / "source.mp4")
  subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=1280x720:r=30:d=3",
                  "-f", "lavfi", "-i", "sine=f=440:d=3", "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac",
                  "-shortest", source], check=True)
  scene_payload = _scene().model_dump(mode="json")
  scene_payload["timeline"][0]["source"].update(start=0.017233, end=2.517233)  # même défaut : plus de 3 décimales
  parsed = parse_scene(scene_payload, SceneLimits())
  work = tmp_path / "work"
  work.mkdir()
  ass = await subtitles_module.build_subtitles_file(parsed, {0: "en"}, str(work), LEASE)
  assert ass and db.whisper_calls == 1
  plan = build_plan(parsed, [await clip_media(source)], [ClipVariables(title="Titre")], SceneLimits(),
                    subtitles_file=ass, fonts_dir=MONTAGE_FONTS_DIR)
  output = str(tmp_path / "final.mp4")
  await render_video(plan, str(tmp_path / "overlays"), output, "regression", lambda progress: None)
  info = await probe(output)
  assert (info.width, info.height) == (1080, 1920) and info.duration == pytest.approx(2.5, abs=0.3)
