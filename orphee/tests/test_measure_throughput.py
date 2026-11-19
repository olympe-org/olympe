import asyncio

import pytest

from app.services import download_strategy


class _FakeProcess:
  def __init__(self, stdout: bytes):
    self._stdout = stdout

  async def communicate(self):
    return self._stdout, b""


def test_measure_throughput_parses_curl_speed(monkeypatch):
  calls = []

  async def fake_exec(*cmd, **kwargs):
    calls.append(cmd)
    return _FakeProcess(b"12345678.9")

  monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

  result = asyncio.run(download_strategy.measure_throughput_bps("https://example.com/v", None))
  assert result == pytest.approx(12345678.9)
  assert "curl" in calls[0]
  assert "--proxy" not in calls[0]


def test_measure_throughput_passes_proxy_when_given(monkeypatch):
  calls = []

  async def fake_exec(*cmd, **kwargs):
    calls.append(cmd)
    return _FakeProcess(b"1000000")

  monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

  asyncio.run(download_strategy.measure_throughput_bps("https://example.com/v", "socks5://127.0.0.1:1080"))
  assert "--proxy" in calls[0]
  assert "socks5://127.0.0.1:1080" in calls[0]


def test_measure_throughput_returns_none_on_garbage_output(monkeypatch):
  async def fake_exec(*cmd, **kwargs):
    return _FakeProcess(b"not-a-number")

  monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

  assert asyncio.run(download_strategy.measure_throughput_bps("https://example.com/v", None)) is None


def test_measure_throughput_returns_none_on_zero_speed(monkeypatch):
  async def fake_exec(*cmd, **kwargs):
    return _FakeProcess(b"0")

  monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

  assert asyncio.run(download_strategy.measure_throughput_bps("https://example.com/v", None)) is None


def test_measure_throughput_returns_none_on_timeout(monkeypatch):
  async def fake_exec(*cmd, **kwargs):
    raise OSError("boom")

  monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

  assert asyncio.run(download_strategy.measure_throughput_bps("https://example.com/v", None)) is None
