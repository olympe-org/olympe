"""Helpers shared by the analysis steps."""
import asyncio
from ... import clipper_store
from ..clipper_errors import ClipperError, map_download_error


def _classify_non_clipper_error(e: Exception) -> ClipperError:
  """Same rule as _tracked_critical_step, for NON critical steps: a RuntimeError (yt-dlp, ffmpeg) goes
  through the catalogue of known patterns instead of becoming an uninformative INTERNAL."""
  return (
    e if isinstance(e, ClipperError) else
    map_download_error(str(e)) if isinstance(e, RuntimeError) else
    ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
  )


def _fmt_hhmmss(seconds: float) -> str:
  h, rem = divmod(int(seconds), 3600)
  m, s = divmod(rem, 60)
  return f"{h:02d}:{m:02d}:{s:02d}"


async def _run_to_completion(work) -> None:
  """Runs `work` to its end even if the caller is cancelled meanwhile; the cancellation then goes on."""
  task = asyncio.ensure_future(work)
  try:
    await asyncio.shield(task)
  except asyncio.CancelledError:
    while not task.done():
      try:
        await asyncio.shield(task)
      except asyncio.CancelledError:
        continue
      except Exception as e:  # noqa: BLE001
        print(f"[clipper] fin d'analyse interrompue puis en erreur : {e}")
    raise


async def _tracked_critical_step(source_id: str, step: str, coro) -> None:
  """Runs a critical step, whose failure fails the whole analysis: it is marked failed before the error
  propagates, so that `steps` always shows where it broke.

  A string returned by `coro` becomes the message of the finished step."""
  await clipper_store.step_start(source_id, step)
  try:
    result = await coro
    await clipper_store.step_done(source_id, step, message=result if isinstance(result, str) else None)
  except asyncio.CancelledError:
    raise
  except Exception as e:
    # A RuntimeError (ffmpeg, yt-dlp) is mapped through the catalogue of known patterns, e.g.
    # "moov atom not found" gives SOURCE_FILE_CORRUPT rather than INTERNAL.
    err = (
      e if isinstance(e, ClipperError) else
      map_download_error(str(e)) if isinstance(e, RuntimeError) else
      ClipperError("INTERNAL", str(e) or "Erreur interne inattendue.")
    )
    await clipper_store.step_failed(source_id, step, err.code, err.message)
    raise err


async def _project_id_of(source_id: str) -> str | None:
  """The project the analysis was launched from (for the emails' deep link), read from the database:
  the source's in-memory copy does not carry it."""
  try:
    row = await clipper_store.db_get_source(source_id)
  except Exception as e:  # an email link is never a reason to make the analysis fail
    print(f"[clipper] source={source_id} projet introuvable pour le lien du mail : {e!r}")
    return None
  return str(row["project_id"]) if row and row.get("project_id") else None


def _now_iso() -> str:
  from datetime import datetime, timezone
  return datetime.now(timezone.utc).isoformat()
