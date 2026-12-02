import io

from app import log_setup


def test_rotating_sink_writes_to_file(tmp_path):
  path = str(tmp_path / "test.log")
  sink = log_setup._RotatingFileSink(path, max_bytes=10_000, backup_count=3)
  sink.write("hello\n")
  sink.flush()

  with open(path) as f:
    assert f.read() == "hello\n"


def test_rotating_sink_rotates_at_size_limit(tmp_path):
  path = str(tmp_path / "test.log")
  sink = log_setup._RotatingFileSink(path, max_bytes=50, backup_count=3)

  for _ in range(20):
    sink.write("x" * 10 + "\n")
  sink.flush()

  import os
  assert os.path.exists(path)
  assert os.path.exists(f"{path}.1")
  assert os.path.getsize(path) < 500


def test_rotating_sink_never_exceeds_backup_count(tmp_path):
  path = str(tmp_path / "test.log")
  sink = log_setup._RotatingFileSink(path, max_bytes=20, backup_count=2)

  for _ in range(100):
    sink.write("x" * 10 + "\n")
  sink.flush()

  import os
  assert os.path.exists(f"{path}.1")
  assert os.path.exists(f"{path}.2")
  assert not os.path.exists(f"{path}.3")


def test_tee_writes_to_both_original_stream_and_sink(tmp_path):
  path = str(tmp_path / "test.log")
  sink = log_setup._RotatingFileSink(path, max_bytes=10_000, backup_count=3)
  original = io.StringIO()
  tee = log_setup._Tee(original, sink)

  tee.write("ligne de log\n")
  tee.flush()

  assert original.getvalue() == "ligne de log\n"
  with open(path) as f:
    assert f.read() == "ligne de log\n"


def test_tee_delegates_unknown_attributes_to_original_stream(tmp_path):
  path = str(tmp_path / "test.log")
  sink = log_setup._RotatingFileSink(path, max_bytes=10_000, backup_count=3)
  original = io.StringIO()
  tee = log_setup._Tee(original, sink)

  assert tee.isatty() == original.isatty()


# ── Age: the lines hold IP addresses, so nothing outlives the announced period ──

def _age(path, days):
  import os, time
  old = time.time() - days * 86400
  os.utime(path, (old, old))


def test_the_file_is_closed_at_each_change_of_day(tmp_path):
  from datetime import date, timedelta
  import os
  path = str(tmp_path / "test.log")
  day = {"now": date(2026, 1, 1)}
  sink = log_setup._RotatingFileSink(path, 10_000, 5, max_age_days=30, today=lambda: day["now"])
  sink.write("lundi\n")
  day["now"] += timedelta(days=1)
  sink.write("mardi\n")
  sink.flush()
  assert open(f"{path}.1").read() == "lundi\n"
  assert open(path).read() == "mardi\n"


def test_backups_older_than_the_retention_are_deleted(tmp_path):
  import os
  path = str(tmp_path / "test.log")
  for i, days in ((1, 5), (2, 29), (3, 31), (4, 90)):
    open(f"{path}.{i}", "w").write("x")
    _age(f"{path}.{i}", days)
  log_setup._RotatingFileSink(path, 10_000, 40, max_age_days=30)      # purge at startup
  assert [os.path.exists(f"{path}.{i}") for i in (1, 2, 3, 4)] == [True, True, False, False]


def test_an_old_file_left_by_a_previous_run_is_closed_at_startup(tmp_path):
  import os
  path = str(tmp_path / "test.log")
  open(path, "w").write("hier\n")
  _age(path, 3)
  sink = log_setup._RotatingFileSink(path, 10_000, 40, max_age_days=30)
  sink.write("aujourd'hui\n")
  sink.flush()
  assert open(f"{path}.1").read() == "hier\n"
  assert open(path).read() == "aujourd'hui\n"


def test_without_an_age_limit_nothing_changes(tmp_path):
  import os
  path = str(tmp_path / "test.log")
  open(f"{path}.1", "w").write("x")
  _age(f"{path}.1", 400)
  log_setup._RotatingFileSink(path, 10_000, 5)
  assert os.path.exists(f"{path}.1")
