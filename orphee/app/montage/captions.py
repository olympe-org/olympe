"""Mots horodatés -> phrases et lignes de sous-titres (fonctions pures).

Les temps sont en secondes ; l'appelant choisit le repère (timeline source
pour le découpage en phrases à traduire, temps local du clip pour l'ASS)."""
from dataclasses import dataclass, replace

# Une pause plus longue que ça entre deux mots ouvre une nouvelle ligne.
LINE_PAUSE_SECONDS = 0.5
# ... et une nouvelle phrase (unité de traduction).
PHRASE_PAUSE_SECONDS = 0.8
MAX_WORDS_PER_PHRASE = 25
SENTENCE_END = (".", "!", "?", "…")


@dataclass(frozen=True)
class TimedWord:
  text: str
  start: float
  end: float
  breaks_after: bool = False   # fin de phrase : la ligne s'arrête là quoi qu'il arrive


@dataclass(frozen=True)
class Phrase:
  text: str
  start: float
  end: float


BOUND_TOLERANCE_SECONDS = 0.001  # précision des colonnes NUMERIC(.., 3)


def words_from_transcript(raw_words: list[dict], start: float, end: float) -> list[TimedWord]:
  """Mots de [start, end] (timeline source), tels que stockés par la
  transcription (`word`, `start`, `end`).

  Bornes comparées à la milliseconde près : le cache des transcriptions est
  indexé à la milliseconde (NUMERIC(.., 3)), une ligne écrite pour des bornes
  à 0,3 ms près des nôtres est réutilisée — son premier mot ne doit pas être
  filtré pour un écart de précision."""
  return [
    TimedWord(text=str(w["word"]).strip(), start=float(w["start"]), end=float(w["end"]))
    for w in raw_words if start - BOUND_TOLERANCE_SECONDS <= float(w["start"]) < end - BOUND_TOLERANCE_SECONDS
    and str(w["word"]).strip()
  ]


def _ends_sentence(text: str) -> bool:
  return text.rstrip("\"'»)").endswith(SENTENCE_END)


def split_phrases(words: list[TimedWord]) -> list[Phrase]:
  """Phrases à traduire : fin de phrase ponctuée, longue pause, ou longueur max."""
  phrases: list[Phrase] = []
  current: list[TimedWord] = []
  for index, word in enumerate(words):
    current.append(word)
    following = words[index + 1] if index + 1 < len(words) else None
    pause = following is not None and following.start - word.end > PHRASE_PAUSE_SECONDS
    if following is None or pause or _ends_sentence(word.text) or len(current) >= MAX_WORDS_PER_PHRASE:
      phrases.append(Phrase(" ".join(w.text for w in current), current[0].start, current[-1].end))
      current = []
  return phrases


def approximate_words(phrase: Phrase) -> list[TimedWord]:
  """Durée de la phrase répartie sur ses mots au prorata de leur longueur."""
  tokens = phrase.text.split()
  if not tokens:
    return []
  total_chars = sum(len(t) for t in tokens)
  duration = phrase.end - phrase.start
  words, cursor = [], phrase.start
  for index, token in enumerate(tokens):
    share = duration * len(token) / total_chars
    words.append(TimedWord(token, cursor, cursor + share, breaks_after=index == len(tokens) - 1))
    cursor += share
  return words


def phrase_words(phrases: list[Phrase]) -> list[TimedWord]:
  return [word for phrase in phrases for word in approximate_words(phrase)]


def split_lines(words: list[TimedWord], max_words: int) -> list[list[TimedWord]]:
  """Lignes affichées : au plus `max_words` mots, coupure aux pauses et aux
  fins de phrase."""
  lines: list[list[TimedWord]] = []
  current: list[TimedWord] = []
  for index, word in enumerate(words):
    current.append(word)
    following = words[index + 1] if index + 1 < len(words) else None
    pause = following is not None and following.start - word.end > LINE_PAUSE_SECONDS
    if following is None or pause or word.breaks_after or _ends_sentence(word.text) or len(current) >= max_words:
      lines.append(current)
      current = []
  return lines


def shift(words: list[TimedWord], offset: float) -> list[TimedWord]:
  return [replace(w, start=w.start + offset, end=w.end + offset) for w in words]
