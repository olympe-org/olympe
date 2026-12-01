"""What happens when an analysis fails."""
from ... import clipper_store
from ..clipper_errors import ClipperError, error_kind_for_code
from ..email import send_clipper_analysis_failed
from .common import _project_id_of


async def _handle_failure(source_id: str, user_id: str, err: ClipperError, attempt: int = 1, max_attempts: int = 1) -> None:
  """The e-mail and the failure counter only apply to a FINAL failure (last attempt, or a permanent
  error). A transient one with attempts left must not notify the user."""
  is_final = attempt >= max_attempts or error_kind_for_code(err.code) == "permanent"

  if not is_final:
    print(f"[clipper] source={source_id} échec transitoire (tentative {attempt}/{max_attempts}), "
          f"nouvelle tentative automatique attendue [{err.code}]: {err.message}")
    await clipper_store.update_source(
      source_id, status=clipper_store.ANALYZING,
      message=f"Nouvelle tentative en cours ({attempt}/{max_attempts})...",
      error=err.message, error_code=err.code,
    )
    return

  print(f"[clipper] source={source_id} FAILED [{err.code}]: {err.message}")
  await clipper_store.update_source(source_id, status=clipper_store.FAILED, error=err.message, error_code=err.code)
  await clipper_store.db_record_failure(user_id)

  # Files are kept so that /retry can reuse them; the storage cleaner removes them later.

  source = clipper_store.get_source(source_id) or {}
  await send_clipper_analysis_failed(user_id, source_id, source.get("title"), err.message, await _project_id_of(source_id))
