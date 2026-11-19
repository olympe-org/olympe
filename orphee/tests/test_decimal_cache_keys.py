"""Revue des caches / idempotences qui comparent des secondes (colonnes
NUMERIC(10,3)) — même normalisation à l'écriture et à la lecture.

Cas revus (voir le détail dans le compte rendu de la revue du 2026-11-19) :
- transcription par extrait : clé à la milliseconde, y compris sur les
  arrondis « demi » (…0005) — test_montage_subtitles_cache_regression.py pour
  le cas d'origine ;
- tranches Gemini : comparaison avec tolérance (0,05 s) → OK, verrouillé ici ;
- brut local de l'analyse réutilisé par le montage : bornes comparées sans
  tolérance (corrigé) ;
- mots d'une transcription en cache filtrés sur les bornes de la scène
  (corrigé) ;
- traductions (clé = id de transcription + langue + modèle), recadrages par
  chaîne (JSONB, clé texte/entier), segments téléchargés (en mémoire) : aucune
  décimale dans une clé persistée."""
import asyncio
from decimal import ROUND_HALF_UP, Decimal

import pytest

from app import clipper_store
from app.montage import source_prep
from app.montage.captions import TimedWord, words_from_transcript
from app.montage.scene import MomentSource
from app.services import clipper_extract_transcribe as extract_module
from app.services.clipper_chunking import _cached_chunk_is_reusable

pytestmark = pytest.mark.asyncio


# ── Transcription par extrait : l'écriture et la lecture reçoivent la même clé ──

def _db_round(value: float) -> Decimal:
  """Ce que NUMERIC(.., 3) stocke pour la valeur textuelle envoyée par le driver."""
  return Decimal(repr(value)).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


@pytest.mark.parametrize("start,end", [
  (849.017233, 894.517233),   # le cas du rendu 801561b9
  (849.0175, 894.5175),       # « demi » : l'arrondi Python (pair) et celui de la base (haut) divergent
  (0.0005, 1.0005), (12.3455, 20.9995), (1e-4, 3599.9996),
])
async def test_transcript_write_and_read_use_the_same_millisecond_key(monkeypatch, tmp_path, start, end):
  keys = {"read": [], "write": []}
  rows = {}

  async def get(moment_id, s, e, language, model):
    keys["read"].append((s, e))
    return rows.get((_db_round(s), _db_round(e)))   # égalité exacte, comme la base

  async def create(moment_id, s, e, language, model):
    keys["write"].append((s, e))
    rows[(_db_round(s), _db_round(e))] = {"id": "r1", "status": "pending", "words": None}
    return "r1"

  async def finish(record_id, words, minutes, cost):
    for row in rows.values():
      row.update(status="done", words=words)

  async def noop(*a, **kw):
    return None

  audio = tmp_path / "a.mp3"
  audio.write_bytes(b"x")
  calls = []

  async def whisper(path, language=None):
    calls.append(1)
    return [{"word": "a", "start": 0.0, "end": 0.2}]

  monkeypatch.setattr(clipper_store, "db_get_moment_for_transcription", lambda m: asyncio.sleep(0, {
    "purged_at": None, "audio_language_used": "en", "start_seconds": 0, "end_seconds": 1,
    "requested_start_seconds": 0.0, "audio_path": str(audio)}))
  monkeypatch.setattr(clipper_store, "db_get_extract_transcript", get)
  monkeypatch.setattr(clipper_store, "db_create_extract_transcript_pending", create)
  monkeypatch.setattr(clipper_store, "db_finish_extract_transcript", finish)
  monkeypatch.setattr(clipper_store, "db_log_global_cost", noop)
  monkeypatch.setattr(extract_module.ffmpeg, "ensure_valid_media", noop)
  monkeypatch.setattr(extract_module.ffmpeg, "extract_audio_segment_mono", noop)
  monkeypatch.setattr(extract_module.transcribe_service, "transcribe_words", whisper)

  await extract_module.transcribe_extract("m", start, end)
  await extract_module.transcribe_extract("m", start, end)
  assert len(calls) == 1, "la 2e lecture doit trouver la ligne : sinon Whisper est refacturé"
  assert all(round(v, 3) == v for pair in keys["read"] + keys["write"] for v in pair)  # que des millisecondes


async def test_the_store_functions_normalise_their_bounds_too(monkeypatch):
  """db_get / db_create arrondissent eux-mêmes : un autre appelant ne peut pas réintroduire l'écart."""
  sent = []

  class Cursor:
    async def execute(self, sql, params):
      sent.append(params)

    async def fetchone(self):
      return {"id": "x"}

    async def __aenter__(self):
      return self

    async def __aexit__(self, *a):
      return False

  class Conn:
    def cursor(self):
      return Cursor()

    async def commit(self):
      return None

    async def __aenter__(self):
      return self

    async def __aexit__(self, *a):
      return False

  async def connect(*a, **kw):
    return Conn()

  monkeypatch.setattr(clipper_store.psycopg.AsyncConnection, "connect", connect)
  await clipper_store.db_get_extract_transcript("m", 849.017233, 894.517233, None, "whisper-1")
  await clipper_store.db_create_extract_transcript_pending("m", 849.017233, 894.517233, None, "whisper-1")
  assert [p[1:3] for p in sent] == [(849.017, 894.517)] * 2


# ── Tranches Gemini : tolérance, pas d'égalité ──────────────────────────────

def _chunk(start, end):
  return {"gemini_model": "m", "prompt_version": "p", "thinking_level": "LOW", "audio_language": "en",
          "chunk_start_seconds": start, "chunk_end_seconds": end}


async def test_gemini_chunk_stored_in_numeric_3_is_reused_for_unrounded_bounds():
  real_start, real_end = 599.987654, 1199.123456
  cached = _chunk(Decimal("599.988"), Decimal("1199.123"))   # ce que NUMERIC(10,3) renvoie
  assert _cached_chunk_is_reusable(cached, real_start, real_end, "m", "p", "LOW", "en")
  assert not _cached_chunk_is_reusable(_chunk(Decimal("600.100"), Decimal("1199.123")), real_start, real_end, "m", "p", "LOW", "en")


# ── Brut local de l'analyse réutilisé par le montage ────────────────────────

@pytest.fixture
def valid_files(monkeypatch):
  monkeypatch.setattr(source_prep, "_is_valid", lambda path: asyncio.sleep(0, True))


def _moment(start, end):
  return {"raw_path": "/storage/raw.mp4", "requested_start_seconds": Decimal(start), "requested_end_seconds": Decimal(end),
          "purged_at": None}


async def test_local_raw_covers_a_clip_whose_bounds_were_rounded_by_the_database(valid_files):
  # Analyse demandée de 849.0168 à 894.5174 → stockée 849.017 / 894.517 ; l'extrait garde les valeurs exactes.
  source = MomentSource(moment_id="m", start=849.0168, end=894.5174)
  found = await source_prep._local_raw(_moment("849.017", "894.517"), source)
  assert found == ("/storage/raw.mp4", 0.0)   # pas de re-téléchargement, décalage jamais négatif


async def test_local_raw_still_refuses_a_clip_really_outside_the_range(valid_files):
  assert await source_prep._local_raw(_moment("849.017", "894.517"), MomentSource(moment_id="m", start=848.0, end=860.0)) is None
  assert await source_prep._local_raw(_moment("849.017", "894.517"), MomentSource(moment_id="m", start=850.0, end=895.0)) is None


# ── Mots d'une transcription en cache ───────────────────────────────────────

async def test_first_word_survives_a_sub_millisecond_difference_between_cached_and_requested_bounds():
  # Ligne en cache écrite pour 849.0172 (même milliseconde que 849.0174) : son 1er mot est à 849.0172.
  raw = [{"word": "Hello", "start": 849.0172, "end": 849.4}, {"word": "world", "start": 849.5, "end": 849.9}]
  assert [w.text for w in words_from_transcript(raw, 849.0174, 894.5)] == ["Hello", "world"]


async def test_word_outside_the_clip_is_still_filtered():
  raw = [{"word": "avant", "start": 849.0, "end": 849.01}, {"word": "dans", "start": 849.5, "end": 849.6},
         {"word": "après", "start": 894.5, "end": 894.8}]
  assert words_from_transcript(raw, 849.0174, 894.5) == [TimedWord("dans", 849.5, 849.6)]
