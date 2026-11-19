from datetime import date

from app.clipper_store import current_period


def test_mid_month_returns_calendar_month_bounds():
  start, end = current_period(today=date(2026, 11, 16))
  assert start == date(2026, 11, 1)
  assert end == date(2026, 12, 1)


def test_first_day_of_month():
  start, end = current_period(today=date(2026, 11, 1))
  assert start == date(2026, 11, 1)
  assert end == date(2026, 12, 1)


def test_last_day_of_month():
  start, end = current_period(today=date(2026, 11, 30))
  assert start == date(2026, 11, 1)
  assert end == date(2026, 12, 1)


def test_december_rolls_over_to_next_year():
  start, end = current_period(today=date(2026, 12, 25))
  assert start == date(2026, 12, 1)
  assert end == date(2027, 1, 1)


def test_february_leap_year():
  start, end = current_period(today=date(2028, 2, 20))  # 2028 est bissextile
  assert start == date(2028, 2, 1)
  assert end == date(2028, 3, 1)


def test_period_end_is_exclusive_not_last_day():
  _, end = current_period(today=date(2026, 2, 15))
  assert end == date(2026, 3, 1)  # pas le 28 — convention "fin exclue"
