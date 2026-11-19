"""Sous-titres d'un rendu : transcription par extrait (langue d'origine,
cache), traduction si la langue de la piste diffère, puis fichier ASS.

Seuls les clips avec `subtitles_enabled` sont transcrits/traduits."""
import asyncio
import os
import traceback
from typing import Optional

from ..services.clipper_errors import SUBTITLES_FAILED, SUBTITLES_FAILED_ACTION, ClipperError
from ..services.clipper_extract_transcribe import transcribe_extract
from .ass import ClipCaptions, build_ass
from .captions import TimedWord, phrase_words, shift, words_from_transcript
from .scene import MomentSource, Scene, SubtitleTrack
from .translations import needs_translation, translated_phrases

SUBTITLES_FILENAME = "subtitles.ass"


def caption_style(track: SubtitleTrack, translated: bool) -> bool:
  """True = karaoké mot à mot. Une piste traduite n'est en karaoké qu'en
  mode approx_words (mots aux temps approximés) ; en `phrase`, texte simple."""
  if track.mode != "karaoke":
    return False
  return not translated or track.translated_karaoke == "approx_words"


async def _clip_words(source: MomentSource, audio_language: Optional[str], track: SubtitleTrack,
                      lease) -> tuple[list[TimedWord], bool]:
  record = await transcribe_extract(source.moment_id, source.start, source.end, lease=lease)
  words = words_from_transcript(record.get("words") or [], source.start, source.end)
  if not needs_translation(audio_language, track.language):
    return words, False
  phrases = await translated_phrases(str(record["id"]), words, audio_language, track.language)
  return phrase_words(phrases), True


async def build_subtitles_file(scene: Scene, audio_languages: dict[int, Optional[str]], work_dir: str,
                               lease=None) -> Optional[str]:
  """Chemin du fichier ASS, ou None si aucun clip n'a de sous-titres.
  audio_languages : langue audio d'origine par index de clip (sources moment)."""
  if not scene.subtitles:
    return None
  track = scene.subtitles[0]
  captions = []
  for index, clip in enumerate(scene.timeline):
    if not clip.subtitles_enabled or not isinstance(clip.source, MomentSource):
      continue
    try:
      words, translated = await _clip_words(clip.source, audio_languages.get(index), track, lease)
    except ClipperError:
      raise
    except asyncio.CancelledError:
      raise
    except Exception as e:  # bug ou donnée invalide : message clair, classé permanent (pas de 3 tentatives)
      print(f"[montage] sous-titres du clip {index} : {e!r}\n{traceback.format_exc()}")
      raise ClipperError(
        SUBTITLES_FAILED, "La préparation des sous-titres a échoué.", action=SUBTITLES_FAILED_ACTION,
      ) from e
    captions.append(ClipCaptions(index, tuple(shift(words, -clip.source.start)), caption_style(track, translated)))
  if not captions:
    return None
  path = os.path.join(work_dir, SUBTITLES_FILENAME)
  with open(path, "w", encoding="utf-8") as f:
    f.write(build_ass(scene, track, captions))
  return path
