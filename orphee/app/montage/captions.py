"""Mots horodatés -> phrases et lignes de sous-titres (fonctions pures).

Les temps sont en secondes ; l'appelant choisit le repère (timeline source
pour le découpage en phrases à traduire, temps local du clip pour l'ASS)."""
import re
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


# ── Nombres : plusieurs jetons Whisper = UN seul mot ────────────────────────
# Whisper coupe « 1 500 », « $ 250,000 », « 50 % », « 10 K », « 1 v 1 » en
# plusieurs mots ; affichés séparément ils se lisent mal (un « 1 » seul, puis
# « 500 »). Le bloc fusionné est UN mot partout : mise en avant, apparition,
# découpage en lignes, mesure de la pastille, temps approximatifs des pistes
# traduites.

# Au-delà de cet écart entre deux jetons, ce ne sont pas les deux moitiés d'un
# même nombre dit d'une traite.
NUMBER_MAX_GAP_SECONDS = 0.6

_CURRENCY = re.compile(r"^[$€£]$")
_SUFFIX = re.compile(r"^(%|[KMBk])$")
_SEPARATOR = re.compile(r"^[.,]$")
_LEADING_SEPARATOR_DIGITS = re.compile(r"^[.,]\d+[%KMBk]?$")
_STARTS_WITH_DIGIT = re.compile(r"^[$€£]?\d")
_ENDS_WITH_DIGIT = re.compile(r"\d$")
_ENDS_WITH_SEPARATOR_AFTER_DIGIT = re.compile(r"\d[.,]$")
_ENDS_WITH_DIGIT_V = re.compile(r"\dv$")
# début d'un nombre à regrouper : 1 à 3 chiffres (symbole monétaire accepté),
# éventuellement déjà groupés (« 1 500 » puis « 000 »).
_GROUPABLE_HEAD = re.compile(r"^[$€£]?\d{1,3}(?:[ ,.]\d{3})*$")
_THOUSAND_GROUP = re.compile(r"^\d{3}(?:[.,]\d+)?[%KMBk]?$")


def _separator_to_glue(previous: str, current: str, following: str | None) -> str | None:
  """None : `current` ne prolonge pas le nombre `previous` ; sinon le séparateur
  à mettre entre les deux (« » collé, « » + espace pour les groupes de milliers)."""
  next_is_digit = following is not None and _STARTS_WITH_DIGIT.match(following) is not None
  if _CURRENCY.match(previous) and _STARTS_WITH_DIGIT.match(current):
    return ""                                                  # $ + 250,000
  if _ENDS_WITH_SEPARATOR_AFTER_DIGIT.search(previous) and _STARTS_WITH_DIGIT.match(current):
    return ""                                                  # « 250, » + 000
  if _ENDS_WITH_DIGIT_V.search(previous) and _STARTS_WITH_DIGIT.match(current):
    return ""                                                  # « 1v » + 1
  if _ENDS_WITH_DIGIT.search(previous):
    if _SUFFIX.match(current) or _LEADING_SEPARATOR_DIGITS.match(current):
      return ""                                                # 50 + %   |   10 + K   |   3 + .5
    if (_SEPARATOR.match(current) or current == "v") and next_is_digit:
      return ""                                                # 250 + , + 000   |   1 + v + 1
    if _GROUPABLE_HEAD.match(previous) and _THOUSAND_GROUP.match(current):
      return " "                                               # 1 + 500   |   2 000 + 000
  return None


def merge_number_tokens(tokens: list[str]) -> list[str]:
  """Jetons texte -> mots, les jetons d'un même nombre fusionnés (« 1 », « 500 » -> « 1 500 »)."""
  merged: list[str] = []
  for index, token in enumerate(tokens):
    following = tokens[index + 1] if index + 1 < len(tokens) else None
    separator = _separator_to_glue(merged[-1], token, following) if merged else None
    if separator is None:
      merged.append(token)
    else:
      merged[-1] += separator + token
  return merged


def merge_number_words(words: list[TimedWord]) -> list[TimedWord]:
  """Fusionne les mots qui forment un nombre. Le bloc prend le début du premier
  jeton et la fin du dernier ; `breaks_after` du dernier est conservé. Pas de
  fusion si une pause (> NUMBER_MAX_GAP_SECONDS) ou une fin de phrase sépare
  les jetons."""
  merged: list[TimedWord] = []
  for index, word in enumerate(words):
    following = words[index + 1].text if index + 1 < len(words) else None
    previous = merged[-1] if merged else None
    separator = None
    if previous is not None and word.start - previous.end <= NUMBER_MAX_GAP_SECONDS and not previous.breaks_after:
      separator = _separator_to_glue(previous.text, word.text, following)
    if separator is None:
      merged.append(word)
    else:
      merged[-1] = TimedWord(previous.text + separator + word.text, previous.start, word.end, word.breaks_after)
  return merged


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
  raw = phrase.text.split()
  if not raw:
    return []
  tokens = merge_number_tokens(raw)  # « 1 500 » = un seul mot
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
