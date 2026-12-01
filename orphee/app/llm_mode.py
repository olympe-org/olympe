"""LLM_MODE: `real` (default) calls the paid providers, `fake` never does.

In fake mode every paid service answers from services/llm_fake.py, and `ensure_real_call` — placed
right before each provider client is built — makes any path without a canned answer FAIL instead of
reaching the provider. The mode is read at call time from config.LLM_MODE."""
from . import config
from .services.clipper_errors import ClipperError

# Model name written wherever a result is cached or traced: a fake answer must never be reused as a
# real one once the mode is switched back.
FAKE_MODEL = "fake-llm"


def is_fake() -> bool:
  return config.LLM_MODE == "fake"


def model_name(real_model: str) -> str:
  return FAKE_MODEL if is_fake() else real_model


def ensure_real_call(operation: str) -> None:
  """To be called right before building a paid provider client."""
  if is_fake():
    raise ClipperError(
      "AI_UNAVAILABLE",
      f"LLM_MODE=fake : appel payant refusé ({operation}). Ce chemin n'a pas de réponse factice.",
    )


def log_startup(process: str) -> None:
  detail = (
    "aucun appel aux fournisseurs payants (Gemini, OpenAI, Resend), réponses factices"
    if is_fake() else "les fournisseurs payants sont appelés"
  )
  print(f"[llm] {process} : LLM_MODE={config.LLM_MODE} — {detail}.")
