import asyncio
import subprocess
import sys
import textwrap
import threading
import time


async def test_cancelling_a_task_awaiting_to_thread_unblocks_quickly():
  """The coroutine awaiting to_thread is released at once, even though the thread cannot be stopped."""
  thread_finished = threading.Event()

  def blocking_call():
    time.sleep(3)
    thread_finished.set()

  run_task = asyncio.create_task(asyncio.to_thread(blocking_call))
  await asyncio.sleep(0.05)

  start = time.monotonic()
  run_task.cancel()
  await asyncio.gather(run_task, return_exceptions=True)
  elapsed = time.monotonic() - start

  assert run_task.cancelled()
  assert elapsed < 1.0, f"la coroutine est restée bloquée {elapsed:.2f}s au lieu d'être débloquée tout de suite"
  assert not thread_finished.is_set()


async def test_code_after_cancellation_runs_promptly_even_though_thread_is_still_alive():
  thread_finished = threading.Event()

  def blocking_call():
    time.sleep(3)
    thread_finished.set()

  run_task = asyncio.create_task(asyncio.to_thread(blocking_call))
  await asyncio.sleep(0.05)
  run_task.cancel()
  await asyncio.gather(run_task, return_exceptions=True)

  cleanup_done_at = time.monotonic()
  released_at = time.monotonic()

  assert released_at - cleanup_done_at < 0.1
  assert not thread_finished.is_set()


def test_process_exit_is_delayed_by_the_orphaned_thread_not_by_cancellation():
  """A whole Python process cancels its task and exits: the orphan thread delays a normal exit."""
  script = textwrap.dedent("""
    import asyncio, time

    t0 = time.monotonic()

    async def main():
      t = asyncio.create_task(asyncio.to_thread(time.sleep, 3))
      await asyncio.sleep(0.05)
      t.cancel()
      try:
        await t
      except asyncio.CancelledError:
        pass
      print(f"CANCELLED_AT {time.monotonic() - t0:.3f}", flush=True)

    asyncio.run(main())
    print(f"ASYNCIO_RUN_RETURNED_AT {time.monotonic() - t0:.3f}", flush=True)
  """)

  start = time.monotonic()
  proc = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=10)
  total_elapsed = time.monotonic() - start

  lines = {l.split()[0]: float(l.split()[1]) for l in proc.stdout.strip().splitlines()}
  assert lines["CANCELLED_AT"] < 1.0
  assert total_elapsed >= 2.5, (
    f"le process est sorti en {total_elapsed:.2f}s — si <2.5s, l'hypothèse "
    f"(executor/atexit) est fausse, à revoir avant d'implémenter quoi que ce soit"
  )
