"""LLM_MODE=fake: every paid service answers without any network request, and a paid path with no
canned answer fails loudly instead of reaching the provider."""
import ast
import os
import pathlib
import socket
import subprocess
import sys

import pytest

from app import config, llm_mode
from app.services import (
  gemini_clipper, gemini_verify, pricing, transcribe, translate,
)
from app.services.clipper_errors import ClipperError

APP_DIR = pathlib.Path(__file__).resolve().parents[1] / "app"
# The only modules allowed to import a paid SDK. Adding one means giving it a fake answer and a guard.
PAID_SDK_MODULES = {
  "services/gemini_clipper.py", "services/gemini_verify.py", "services/translate.py",
  "services/transcribe.py", "services/email/common.py",
}
PAID_SDKS = {"openai", "google", "resend", "anthropic"}


@pytest.fixture
def fake(monkeypatch):
  """Fake mode, keys PRESENT (worst case), every provider client and every socket booby-trapped."""
  monkeypatch.setattr(config, "LLM_MODE", "fake")
  attempts = []

  def forbidden(*args, **kwargs):
    attempts.append(args)
    raise AssertionError("tentative d'appel réseau en LLM_MODE=fake")

  monkeypatch.setattr(socket.socket, "connect", forbidden)
  monkeypatch.setattr(socket, "getaddrinfo", forbidden)
  for module in (gemini_clipper, gemini_verify, translate):
    monkeypatch.setattr(module.genai, "Client", forbidden)
    monkeypatch.setattr(module, "GEMINI_API_KEY", "real-looking-key")
  monkeypatch.setattr(transcribe.openai, "OpenAI", forbidden)
  monkeypatch.setattr(transcribe, "OPENAI_API_KEY", "real-looking-key")
  yield attempts
  assert attempts == []


@pytest.mark.parametrize("duration", [20.0, 62.0, 180.0, 600.0, 3600.0])
async def test_detection_returns_valid_moments_inside_the_range(fake, duration):
  contents, tokens_in, tokens_out, thinking, raw = await gemini_clipper.detect_contents(
    "/nowhere.mp4", "youtube", "chaîne", "titre", duration,
  )
  assert contents and raw
  assert (tokens_in, tokens_out, thinking) == (0, 0, 0)
  assert all(0 <= s["start"] < s["end"] <= duration for c in contents for s in c["segments"])


async def test_verification_transcription_and_translation_are_canned(fake, monkeypatch):
  async def duration(path):
    return 8.0

  monkeypatch.setattr(transcribe, "_probe_duration", duration)
  verdict = await gemini_verify.verify_content(["/nowhere.mp4"], [("a", "b")], "t", "d", "t", "h", "d")
  assert verdict["match"] and verdict["worth_a_clip"]
  words = await transcribe.transcribe_words("/nowhere.mp3")
  assert words and words == sorted(words, key=lambda w: w["start"]) and words[-1]["end"] <= 8.0
  result = await translate.translate_texts(["Salut", "#clip"], "fr", "en")
  assert result.texts == ["[en] Salut", "#clip"] and result.model == llm_mode.FAKE_MODEL


async def test_fake_calls_cost_nothing(fake):
  assert await pricing.estimate_analysis_cost(1_000_000, 1_000_000, 60.0) == 0.0
  assert await pricing.estimate_verify_cost(1_000_000, 1_000_000) == 0.0
  assert await pricing.estimate_translate_cost(1_000_000, 1_000_000) == 0.0


@pytest.mark.parametrize("call", [
  lambda: gemini_clipper._upload_and_wait_active("/nowhere.mp4"),
  lambda: gemini_clipper._generate(None, "prompt", 60.0),
  lambda: gemini_verify._generate([], "prompt"),
  lambda: translate._generate("prompt", 1, "model"),
  lambda: transcribe._call_openai("/nowhere.mp3"),
])
def test_a_paid_path_without_a_canned_answer_fails_clearly(fake, call):
  with pytest.raises(ClipperError) as error:
    call()
  assert "LLM_MODE=fake" in error.value.message


def test_only_the_guarded_modules_import_a_paid_sdk():
  importers = set()
  for path in APP_DIR.rglob("*.py"):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
      names = [a.name for a in node.names] if isinstance(node, ast.Import) else (
        [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else []
      )
      if any(name.split(".")[0] in PAID_SDKS for name in names):
        importers.add(path.relative_to(APP_DIR).as_posix())
  assert importers == PAID_SDK_MODULES


def _import_config(**env):
  code = ("from app import config, llm_mode; llm_mode.log_startup('api'); "
          "print([config.OPENAI_API_KEY, config.GEMINI_API_KEY, config.RESEND_API_KEY])")
  return subprocess.run(
    [sys.executable, "-c", code], cwd=APP_DIR.parent, capture_output=True, text=True,
    env={**os.environ, "OPENAI_API_KEY": "k1", "GEMINI_API_KEY": "k2", "RESEND_API_KEY": "k3", **env},
  )


def test_fake_mode_blanks_every_paid_key_and_is_logged_at_startup():
  output = _import_config(LLM_MODE="fake").stdout
  assert "LLM_MODE=fake" in output and "['', '', '']" in output


def test_real_is_the_default_and_a_typo_refuses_to_start():
  assert "['k1', 'k2', 'k3']" in _import_config(LLM_MODE="").stdout
  failed = _import_config(LLM_MODE="fakee")
  assert failed.returncode != 0 and "LLM_MODE invalide" in failed.stderr
