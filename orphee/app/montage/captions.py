"""Timed words -> sentences and subtitle lines (pure functions).

Times are in seconds; the caller chooses the reference (source timeline to split sentences for
translation, clip time for ASS)."""
import re
from dataclasses import dataclass, replace

# a longer pause between two words starts a new line
LINE_PAUSE_SECONDS = 0.5
# ... and a new sentence (the unit of translation)
PHRASE_PAUSE_SECONDS = 0.8
MAX_WORDS_PER_PHRASE = 25
SENTENCE_END = (".", "!", "?", "…")


@dataclass(frozen=True)
class TimedWord:
  text: str
  start: float
  end: float
  breaks_after: bool = False   # end of sentence: the line always stops there


@dataclass(frozen=True)
class Phrase:
  text: str
  start: float
  end: float


BOUND_TOLERANCE_SECONDS = 0.001  # precision of the NUMERIC(.., 3) columns


def words_from_transcript(raw_words: list[dict], start: float, end: float) -> list[TimedWord]:
  """Words of [start, end] (source timeline) as stored by the transcription (`word`, `start`, `end`).

  Bounds are compared at millisecond precision, like the transcript cache index, so that a cached
  row never loses its first word to rounding."""
  return [
    TimedWord(text=str(w["word"]).strip(), start=float(w["start"]), end=float(w["end"]))
    for w in raw_words if start - BOUND_TOLERANCE_SECONDS <= float(w["start"]) < end - BOUND_TOLERANCE_SECONDS
    and str(w["word"]).strip()
  ]


# ── Numbers: several Whisper tokens = ONE word ─────────────────────────────
# Whisper splits "1 500", "$ 250,000", "50 %", "10 K" or "1 v 1" into several words, which read
# badly one by one. The merged block is ONE word everywhere: highlighting, reveal, line breaking,
# pill measuring and approximate times of translated tracks.

# a longer gap means the two tokens are not one number said in one go
NUMBER_MAX_GAP_SECONDS = 0.6

_CURRENCY = re.compile(r"^[$€£]$")
_SUFFIX = re.compile(r"^(%|[KMBk])$")
_SEPARATOR = re.compile(r"^[.,]$")
_LEADING_SEPARATOR_DIGITS = re.compile(r"^[.,]\d+[%KMBk]?$")
_STARTS_WITH_DIGIT = re.compile(r"^[$€£]?\d")
_ENDS_WITH_DIGIT = re.compile(r"\d$")
_ENDS_WITH_SEPARATOR_AFTER_DIGIT = re.compile(r"\d[.,]$")
_ENDS_WITH_DIGIT_V = re.compile(r"\dv$")
# start of a number to group: 1 to 3 digits (currency symbol allowed), possibly already grouped
_GROUPABLE_HEAD = re.compile(r"^[$€£]?\d{1,3}(?:[ ,.]\d{3})*$")
_THOUSAND_GROUP = re.compile(r"^\d{3}(?:[.,]\d+)?[%KMBk]?$")


def _separator_to_glue(previous: str, current: str, following: str | None) -> str | None:
  """None if `current` does not continue the number `previous`, else the separator between them
  ("" to glue, " " between thousands groups)."""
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
  """Text tokens -> words, merging the tokens of one number ("1", "500" -> "1 500")."""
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
  """Merges the words forming a number. The block takes the first start, the last end and the last
  `breaks_after`. A pause (> NUMBER_MAX_GAP_SECONDS) or end of sentence prevents merging."""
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
  """Sentences to translate: end punctuation, long pause or maximum length."""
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
  """Spreads a sentence's duration over its words in proportion to their length."""
  raw = phrase.text.split()
  if not raw:
    return []
  tokens = merge_number_tokens(raw)  # "1 500" is one word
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
  """Displayed lines: at most `max_words` words, broken at pauses and sentence ends."""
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
