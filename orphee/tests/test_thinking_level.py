import pytest
from fastapi import HTTPException

from app.routers.clipper import _resolve_thinking_level


def test_none_stays_none():
  assert _resolve_thinking_level(None) is None


def test_valid_level_is_uppercased():
  assert _resolve_thinking_level("low") == "LOW"
  assert _resolve_thinking_level("Medium") == "MEDIUM"
  assert _resolve_thinking_level("HIGH") == "HIGH"


def test_invalid_level_raises_400():
  with pytest.raises(HTTPException) as exc_info:
    _resolve_thinking_level("ULTRA")
  assert exc_info.value.status_code == 400
