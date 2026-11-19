import pytest

from app.services.clipper_errors import ClipperError
from app.services.clipper_validation import resolve_analysis_range


def test_no_range_short_video_analyzes_whole_video():
  start, end = resolve_analysis_range(duration=300, start=None, end=None)
  assert (start, end) == (0.0, 300.0)


def test_no_range_long_video_requires_range():
  with pytest.raises(ClipperError) as exc:
    resolve_analysis_range(duration=7200, start=None, end=None)
  assert exc.value.code == "RANGE_REQUIRED"


def test_no_range_unknown_duration_requires_range():
  with pytest.raises(ClipperError) as exc:
    resolve_analysis_range(duration=None, start=None, end=None)
  assert exc.value.code == "RANGE_REQUIRED"


def test_range_within_limits_is_accepted():
  start, end = resolve_analysis_range(duration=7200, start=100.0, end=160.0)
  assert (start, end) == (100.0, 160.0)


def test_range_exceeding_max_analysis_seconds_is_rejected():
  with pytest.raises(ClipperError) as exc:
    resolve_analysis_range(duration=10000, start=0.0, end=4000.0)
  assert exc.value.code == "VIDEO_TOO_LONG"


def test_only_start_given_is_rejected():
  with pytest.raises(ValueError):
    resolve_analysis_range(duration=300, start=10.0, end=None)


def test_only_end_given_is_rejected():
  with pytest.raises(ValueError):
    resolve_analysis_range(duration=300, start=None, end=10.0)


def test_end_before_start_is_rejected():
  with pytest.raises(ValueError):
    resolve_analysis_range(duration=300, start=50.0, end=10.0)


def test_end_past_duration_is_rejected():
  with pytest.raises(ValueError):
    resolve_analysis_range(duration=100, start=0.0, end=150.0)
