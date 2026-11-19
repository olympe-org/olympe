from app.services.clipper_timeline import offset_contents, offset_words


def test_offset_contents_shifts_every_segment():
  contents = [{"format": "solo", "title": "t", "segments": [{"start": 10.0, "end": 70.0}]}]
  out = offset_contents(contents, 100.0)
  assert out[0]["segments"][0] == {"start": 110.0, "end": 170.0}


def test_offset_contents_shifts_all_segments_of_a_compilation():
  contents = [{"format": "compilation", "segments": [
    {"start": 10.0, "end": 40.0}, {"start": 100.0, "end": 130.0},
  ]}]
  out = offset_contents(contents, 50.0)
  assert out[0]["segments"][0] == {"start": 60.0, "end": 90.0}
  assert out[0]["segments"][1] == {"start": 150.0, "end": 180.0}


def test_offset_zero_is_a_noop():
  contents = [{"format": "solo", "segments": [{"start": 10.0, "end": 70.0}]}]
  assert offset_contents(contents, 0.0) == contents


def test_offset_words_shifts_each_word():
  words = [{"word": "hi", "start": 1.0, "end": 1.5}]
  out = offset_words(words, 100.0)
  assert out[0]["start"] == 101.0
  assert out[0]["end"] == 101.5


def test_offset_preserves_other_fields():
  contents = [{"format": "solo", "title": "t", "score": 80, "segments": [{"start": 1.0, "end": 60.0}]}]
  out = offset_contents(contents, 10.0)
  assert out[0]["title"] == "t"
  assert out[0]["score"] == 80
