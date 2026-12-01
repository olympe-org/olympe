"""Cancelling a task of the queue, whatever its kind.

A task a worker holds is only flagged: that worker stops it and cleans up (worker.py). A task still
in the queue is held by nobody: it is cancelled at once, and cleaned up here the same way."""
from . import task_queue


def _hooks() -> dict:
  # Imported when called: these modules import the routers, which import this one.
  from .clipper_task_handler import TASK_CANCEL_HOOKS as clipper
  from .montage_task_handler import TASK_CANCEL_HOOKS as montage
  from .video_download_task_handler import TASK_CANCEL_HOOKS as video
  return {**clipper, **video, **montage}


async def cancel(task_id: str) -> bool:
  """True when THIS call is the one that asked for the cancellation: what must happen once per
  cancellation (a mail) depends on it. False if it had been asked already, or the task has ended."""
  task = await task_queue.request_cancel(task_id)
  if task is None:
    return False
  if task["status"] == "cancelled":
    hook = _hooks().get(task["task_type"])
    if hook is not None:
      try:
        await hook(task)
      except Exception as e:
        # Back in the queue, still flagged: a worker takes it and does the cleaning, never the work.
        print(f"[cancel] task={task_id} : nettoyage impossible, confié au worker ({e!r})")
        await task_queue.reopen_for_cancellation(task_id)
  return not task["was_requested"]
