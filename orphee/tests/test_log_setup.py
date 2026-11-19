"""Logs persistants (brief phase A, résistance, suite, 2026-11-18) : doivent
survivre à un rebuild/restart (écrits sur un volume, pas seulement dans
`docker logs`) et rester bornés en taille (rotation)."""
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
    sink.write("x" * 10 + "\n")  # ~220 octets au total, dépasse 50 plusieurs fois
  sink.flush()

  import os
  assert os.path.exists(path)
  assert os.path.exists(f"{path}.1")
  # Le fichier courant ne dépasse jamais énormément la limite (rotation dès
  # qu'elle est atteinte, pas accumulée indéfiniment).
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
  assert not os.path.exists(f"{path}.3")  # jamais plus que backup_count archives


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

  assert tee.isatty() == original.isatty()  # délégué, jamais intercepté
