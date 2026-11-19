from app.services.recalibrate import recalibrate_moments

WORDS = [
  {"word": "hello", "start": 10.0, "end": 10.5},
  {"word": "world", "start": 10.6, "end": 11.0},
  {"word": "this",  "start": 13.0, "end": 13.3},
  {"word": "is",    "start": 13.3, "end": 13.5},
  {"word": "fine",  "start": 13.6, "end": 14.0},
]


def _content(segments):
  return {"format": "solo", "title": "t", "segments": segments}


def test_snaps_segment_start_to_word_start_when_inside_a_word():
  contents = [_content([{"start": 10.3, "end": 11.0}])]  # 10.3 tombe dans "hello"
  out = recalibrate_moments(contents, WORDS)
  assert out[0]["segments"][0]["start"] == 10.0


def test_snaps_segment_end_to_word_end_when_inside_a_word():
  contents = [_content([{"start": 10.0, "end": 10.3}])]  # 10.3 tombe dans "hello"
  out = recalibrate_moments(contents, WORDS)
  assert out[0]["segments"][0]["end"] == 10.5


def test_start_in_silence_gap_snaps_forward_to_next_word():
  contents = [_content([{"start": 11.5, "end": 13.3}])]  # entre "world" et "this"
  out = recalibrate_moments(contents, WORDS)
  assert out[0]["segments"][0]["start"] == 13.0


def test_end_in_silence_gap_snaps_backward_to_previous_word():
  contents = [_content([{"start": 10.0, "end": 12.0}])]  # entre "world" et "this"
  out = recalibrate_moments(contents, WORDS)
  assert out[0]["segments"][0]["end"] == 11.0


def test_recalibrates_every_segment_of_a_compilation_independently():
  contents = [_content([
    {"start": 10.3, "end": 11.0},  # 10.3 dans "hello" -> snap à 10.0
    {"start": 13.0, "end": 13.4},  # 13.4 dans "is" -> snap à 13.5
  ])]
  out = recalibrate_moments(contents, WORDS)
  assert out[0]["segments"][0]["start"] == 10.0
  assert out[0]["segments"][1]["end"] == 13.5


def test_preserves_other_content_fields():
  contents = [{"format": "short", "title": "Un titre", "category": "funny",
               "segments": [{"start": 10.3, "end": 10.3}]}]
  out = recalibrate_moments(contents, WORDS)
  assert out[0]["title"] == "Un titre"
  assert out[0]["category"] == "funny"


def test_no_words_returns_contents_unchanged():
  contents = [_content([{"start": 10.3, "end": 11.2}])]
  assert recalibrate_moments(contents, []) == contents
