"""Comparing a requested change with the stored row, so that a save which changes nothing writes nothing."""
from typing import Any


def differs(new: Any, old: Any) -> bool:
  """Whether `new` is a real change from `old` (numbers compare by value: 10 equals 10.0)."""
  if isinstance(new, (int, float)) and isinstance(old, (int, float)) and not isinstance(new, bool):
    return float(new) != float(old)
  return new != old


def same_number(a: Any, b: Any) -> bool:
  """Equality of two optional numbers (None only equals None)."""
  return (float(a) if a is not None else None) == (float(b) if b is not None else None)
