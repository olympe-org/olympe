"""State of the service, for the public status page. Free checks only (database, disk, queue,
workers, recent task results, circuit breakers): no provider is ever called.

The API process takes one sample per component every STATUS_CHECK_INTERVAL_SECONDS and keeps
STATUS_HISTORY_DAYS of them. While the API is down nothing is sampled: such a gap is UNKNOWN, never
counted as available (watching a full outage takes a monitor hosted elsewhere)."""
import asyncio
from datetime import date, datetime, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from . import admin_settings, clipper_store, config, pg, task_queue
from .storage import reservations

OPERATIONAL, DEGRADED, DOWN, UNKNOWN = "operational", "degraded", "down", "unknown"
TIMEZONE = "Europe/Paris"
# id -> (public name, queue whose worker it needs, task type)
COMPONENTS = {
  "api": ("API", None, None),
  "queue": ("File de tâches", None, None),
  "analysis": ("Analyse Clips IA", "clipper", "clipper_analysis"),
  "render": ("Montage", "video", "montage_render"),
  "download": ("Téléchargement", "video", "video_download"),
  "storage": ("Stockage", None, None),
}
# The queues the service runs: a task of any other one (tests, experiments) counts nowhere.
QUEUES = sorted({queue for _, queue, _ in COMPONENTS.values() if queue})
# How long a queued task has waited. One never started waits since it was created, even when it was
# put back for lack of a free slot (that moves `run_at` every few seconds); one tried before waits
# since it became due again.
_WAIT = "extract(epoch FROM now() - min(CASE WHEN attempt = 0 THEN created_at ELSE run_at END) " \
        "FILTER (WHERE status = 'queued' AND (attempt = 0 OR run_at <= now())))::float8"
_SEVERITY = {OPERATIONAL: 0, UNKNOWN: 1, DEGRADED: 2, DOWN: 3}


def worst(states: list[str]) -> str:
  return max(states, key=_SEVERITY.__getitem__, default=UNKNOWN)


# ── Judgement (pure) ─────────────────────────────────────────────────────────

def task_state(worker_alive: bool, failures: int, finished: int, oldest_wait_seconds: Optional[float]) -> str:
  """A kind of task: down without a worker; degraded when the recent tasks all failed (at least
  STATUS_FAILED_TASKS_DEGRADED of them) or one has waited too long."""
  if not worker_alive:
    return DOWN
  if finished >= config.STATUS_FAILED_TASKS_DEGRADED and failures == finished:
    return DEGRADED
  if oldest_wait_seconds is not None and oldest_wait_seconds > config.STATUS_QUEUE_WAIT_DEGRADED_SECONDS:
    return DEGRADED
  return OPERATIONAL


def day_summaries(rows: list[dict], today: date, days: int) -> list[dict]:
  """One entry per day, oldest first. `availability`: share of that day's checks that were not
  "down", in percent; null on a day without any check."""
  found = {r["day"]: r for r in rows}
  result = []
  for back in range(days - 1, -1, -1):
    day = today - timedelta(days=back)
    row = found.get(day)
    if row is None:
      result.append({"date": day.isoformat(), "state": UNKNOWN, "availability": None})
      continue
    state = DOWN if row["down"] else DEGRADED if row["degraded"] else OPERATIONAL
    result.append({"date": day.isoformat(), "state": state,
                   "availability": round(100 * (row["total"] - row["down"]) / row["total"], 2)})
  return result


# ── Checks ───────────────────────────────────────────────────────────────────

async def heartbeat(queues: list[str]) -> None:
  """Written by each worker for the queues it serves."""
  for queue in queues:
    await pg.fetch_one(
      "INSERT INTO orphee_service_heartbeats (name) VALUES (%s) ON CONFLICT (name) DO UPDATE SET seen_at = now() "
      "RETURNING name", (f"worker:{queue}",))


async def _alive_queues() -> set[str]:
  rows = await pg.fetch_all(
    "SELECT name FROM orphee_service_heartbeats WHERE seen_at > now() - make_interval(secs => %s)",
    (config.STATUS_WORKER_STALE_SECONDS,))
  return {r["name"].split(":", 1)[1] for r in rows}


async def _oldest_wait() -> Optional[float]:
  """Across every kind of task of the service's queues."""
  row = await pg.fetch_one(f"SELECT {_WAIT} AS oldest_wait FROM orphee_tasks WHERE queue_name = ANY(%s)", (QUEUES,))
  return row["oldest_wait"]


async def _task_figures(task_type: str, queue: str) -> dict:
  return await pg.fetch_one(
    "SELECT count(*) FILTER (WHERE status = 'failed' AND finished_at > now() - make_interval(mins => %(m)s)"
    "                        AND error_kind IS DISTINCT FROM 'permanent')::int AS failures,"
    "  count(*) FILTER (WHERE (status = 'done' OR (status = 'failed' AND error_kind IS DISTINCT FROM 'permanent'))"
    "                   AND finished_at > now() - make_interval(mins => %(m)s))::int AS finished,"
    f"  {_WAIT} AS oldest_wait "
    "FROM orphee_tasks WHERE task_type = %(type)s AND queue_name = %(queue)s",
    {"m": config.STATUS_FAILURE_WINDOW_MINUTES, "type": task_type, "queue": queue})


async def _suspended(component: str) -> bool:
  """The team (or the billing circuit breaker) stopped this feature."""
  if component == "analysis":
    return bool(await admin_settings.get_effective("kill_switch_analyses", False)
                or await clipper_store.db_is_billing_kill_switch_active())
  if component == "render":
    return bool(await admin_settings.get_effective("kill_switch_renders", False))
  return False


async def check() -> dict[str, str]:
  """The state of every component now. A database that cannot answer makes everything "down" but
  the API itself, which is answering."""
  try:
    alive = await _alive_queues()
    states = {"api": OPERATIONAL}
    for component, (_, queue, task_type) in COMPONENTS.items():
      if task_type is None:
        continue
      figures = await _task_figures(task_type, queue)
      state = task_state(queue in alive, figures["failures"], figures["finished"], figures["oldest_wait"])
      if state != DOWN and await _suspended(component):
        state = DOWN
      if component == "download" and state == OPERATIONAL:
        breaker = await task_queue.get_circuit_breaker_state(task_queue.RESOURCE_PI_DOWNLOAD)
        if breaker and breaker.get("state") == "open":
          state = DEGRADED
      states[component] = state
    needed = set(QUEUES)
    states["queue"] = OPERATIONAL if needed <= alive else DEGRADED if needed & alive else DOWN
    if states["queue"] == OPERATIONAL:
      waiting = await _oldest_wait()
      if waiting is not None and waiting > config.STATUS_QUEUE_WAIT_DEGRADED_SECONDS:
        states["queue"] = DEGRADED
  except Exception as e:  # noqa: BLE001
    print(f"[status] contrôle impossible : {e}")
    return {"api": OPERATIONAL, **{c: DOWN for c in COMPONENTS if c != "api"}}
  try:
    states["storage"] = DEGRADED if (await reservations.current_state()).blocked else OPERATIONAL
  except Exception as e:  # noqa: BLE001
    print(f"[status] stockage illisible : {e}")
    states["storage"] = DOWN
  return states


async def sample_once() -> dict[str, str]:
  states = await check()
  async with pg.transaction() as conn:
    for component, state in states.items():
      await conn.execute("INSERT INTO orphee_status_samples (component, state) VALUES (%s, %s)", (component, state))
    # Only these measurements age out; nothing of an account is touched.
    await conn.execute("DELETE FROM orphee_status_samples WHERE checked_at < now() - make_interval(days => %s)",
                       (config.STATUS_HISTORY_DAYS + 1,))
  return states


async def sampler_loop() -> None:
  while True:
    try:
      await sample_once()
    except Exception as e:  # noqa: BLE001 - the loop survives a database outage or a missing migration
      print(f"[status] échantillon non enregistré : {e}")
    await asyncio.sleep(config.STATUS_CHECK_INTERVAL_SECONDS)


# ── Incidents ────────────────────────────────────────────────────────────────

async def _with_updates(incidents: list[dict]) -> list[dict]:
  if not incidents:
    return []
  updates = await pg.fetch_all(
    "SELECT incident_id, status, message, created_at FROM orphee_incident_updates WHERE incident_id = ANY(%s) "
    "ORDER BY created_at", ([i["id"] for i in incidents],))
  return [{**i, "id": str(i["id"]),
           "updates": [{k: u[k] for k in ("status", "message", "created_at")} for u in updates if u["incident_id"] == i["id"]]}
          for i in incidents]


async def incidents(resolved: bool) -> list[dict]:
  where = ("resolved_at IS NOT NULL AND resolved_at > now() - make_interval(days => %s)" if resolved
           else "resolved_at IS NULL AND %s::int IS NOT NULL")
  return await _with_updates(await pg.fetch_all(
    f"SELECT id, title, impact, components, status, created_at, resolved_at FROM orphee_incidents WHERE {where} "
    "ORDER BY created_at DESC LIMIT 50", (config.STATUS_HISTORY_DAYS,)))


async def incident(incident_id: str) -> Optional[dict]:
  rows = await pg.fetch_all(
    "SELECT id, title, impact, components, status, created_at, resolved_at FROM orphee_incidents WHERE id = %s",
    (incident_id,))
  return (await _with_updates(rows) or [None])[0]


async def create_incident(title: str, impact: str, components: list[str], status: str, message: str) -> dict:
  async with pg.transaction() as conn:
    cursor = await conn.execute(
      "INSERT INTO orphee_incidents (title, impact, components, status, resolved_at) "
      "VALUES (%s, %s, %s, %s, CASE WHEN %s = 'resolved' THEN now() END) RETURNING id",
      (title, impact, components, status, status))
    incident_id = (await cursor.fetchone())["id"]
    await conn.execute("INSERT INTO orphee_incident_updates (incident_id, status, message) VALUES (%s, %s, %s)",
                       (incident_id, status, message))
  return await incident(str(incident_id))


async def add_update(incident_id: str, status: str, message: str) -> Optional[str]:
  """None: unknown incident; "closed": already resolved; "ok" otherwise."""
  async with pg.transaction() as conn:
    row = await (await conn.execute("SELECT resolved_at FROM orphee_incidents WHERE id = %s FOR UPDATE", (incident_id,))).fetchone()
    if row is None:
      return None
    if row["resolved_at"] is not None:
      return "closed"
    await conn.execute(
      "UPDATE orphee_incidents SET status = %s, resolved_at = CASE WHEN %s = 'resolved' THEN now() END WHERE id = %s",
      (status, status, incident_id))
    await conn.execute("INSERT INTO orphee_incident_updates (incident_id, status, message) VALUES (%s, %s, %s)",
                       (incident_id, status, message))
  return "ok"


# ── The public view ──────────────────────────────────────────────────────────

async def public_view(now: Optional[datetime] = None) -> dict:
  """No machine name, no error message, no account data."""
  now = now or datetime.now(timezone.utc)
  today = now.astimezone(ZoneInfo(TIMEZONE)).date()
  days = config.STATUS_HISTORY_DAYS
  latest = {r["component"]: r for r in await pg.fetch_all(
    "SELECT DISTINCT ON (component) component, state, checked_at FROM orphee_status_samples "
    "ORDER BY component, checked_at DESC")}
  rows = await pg.fetch_all(
    f"SELECT component, (checked_at AT TIME ZONE '{TIMEZONE}')::date AS day, count(*)::int AS total,"
    "  count(*) FILTER (WHERE state = 'down')::int AS down, count(*) FILTER (WHERE state = 'degraded')::int AS degraded "
    "FROM orphee_status_samples WHERE checked_at > now() - make_interval(days => %s) GROUP BY 1, 2", (days + 1,))
  fresh = timedelta(seconds=3 * config.STATUS_CHECK_INTERVAL_SECONDS)
  services = []
  for component, (name, _, _) in COMPONENTS.items():
    mine = [r for r in rows if r["component"] == component]
    history = day_summaries(mine, today, days)
    kept = {d["date"] for d in history}
    total = sum(r["total"] for r in mine if r["day"].isoformat() in kept)
    down = sum(r["down"] for r in mine if r["day"].isoformat() in kept)
    sample = latest.get(component)
    state = sample["state"] if sample and now - sample["checked_at"] <= fresh else UNKNOWN
    services.append({"id": component, "name": name, "state": state,
                     "checked_at": sample["checked_at"] if sample else None,
                     "availability_30d": round(100 * (total - down) / total, 2) if total else None, "days": history})
  times = {r["task_type"]: r for r in await pg.fetch_all(
    "SELECT task_type, avg(extract(epoch FROM finished_at - started_at))::float8 AS seconds, count(*)::int AS n "
    "FROM orphee_tasks WHERE status = 'done' AND started_at IS NOT NULL AND finished_at > now() - make_interval(days => %s) "
    "GROUP BY task_type", (days,))}
  durations = [
    {"id": component, "name": name,
     "average_seconds": round(times[task_type]["seconds"], 1) if task_type in times else None,
     "sample_size": times[task_type]["n"] if task_type in times else 0}
    for component, (name, _, task_type) in COMPONENTS.items() if task_type
  ]
  queued = await pg.fetch_one(
    "SELECT count(*)::int AS n FROM orphee_tasks WHERE status = 'queued' AND queue_name = ANY(%s)", (QUEUES,))
  return {
    "state": worst([s["state"] for s in services]), "generated_at": now, "history_days": days,
    "services": services, "task_durations": durations, "queue_length": queued["n"],
    "incidents": {"current": await incidents(resolved=False), "past": await incidents(resolved=True)},
  }
