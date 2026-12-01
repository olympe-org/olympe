import asyncio
import os
import re

import psycopg
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row

from . import log_setup

log_setup.install("api")  # before any print(), see log_setup.py

from . import clipper_store, job_store, llm_mode, service_status
from .config import DATABASE_URL
from .routers import (
  account, admin, admin_clipper, admin_settings, admin_storage, admin_user_content, auth, clipper, credit_costs, mail_assets, montage, montage_renders, offers, projects, publication, shared, status,
  tracking, user_settings, video, videos, youtube,
)
from .task_events import bus as task_event_bus

# Orphée: video creation API.
app = FastAPI(title="Orphée API", version="0.1.0")


@app.on_event("startup")
async def _recover_interrupted_on_startup():
  """job_store and clipper_store keep state in memory: a restart kills background tasks without the
  database knowing."""
  llm_mode.log_startup("api")
  jobs_count = await job_store.db_recover_interrupted_jobs()
  sources_count = await clipper_store.db_recover_interrupted_sources()
  if jobs_count or sources_count:
    print(f"[startup] reprise : {jobs_count} job(s) et {sources_count} source(s) clipper repassés en failed")

  # The analysis runs in the worker process; this LISTEN channel wakes the live streams. The worker,
  # reaper and heartbeat never run in the API process.
  task_event_bus.start()
  # free service status checks, kept 30 days (GET /status)
  app.state.status_sampler = asyncio.create_task(service_status.sampler_loop())


origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if origins:
  app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Job-Title", "Content-Disposition", "X-Montage-Warnings"],
  )

_BAD_UUID = re.compile(r'invalid input syntax for type uuid: "(.*)"', re.DOTALL)


@app.exception_handler(psycopg.errors.InvalidTextRepresentation)
async def malformed_identifier(request: Request, error: psycopg.errors.InvalidTextRepresentation):
  """"undefined" and the like where an identifier is expected: not found, not a server failure. ONLY
  when the refused value is one the caller sent (address, query or body): otherwise it is our bug and
  stays a 500."""
  match = _BAD_UUID.search(str(error).split("\nCONTEXT")[0])
  if match:
    value = match.group(1)
    sent = {str(v) for v in request.path_params.values()} | set(request.query_params.values())
    body = getattr(request, "_body", b"")
    if value in sent or (value and value.encode() in body):
      print(f"[api] identifiant mal formé sur {request.method} {request.url.path}")
      return JSONResponse(status_code=404, content={"detail": {"code": "NOT_FOUND", "message": "Élément introuvable."}})
  raise error


@app.get("/health")
def health():
  return {"status": "ok"}

@app.get("/metrics")
async def metrics():
  """Public totals (the status page). Never the revenue: that one is GET /admin/metrics."""
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT total_videos_created, total_duration_seconds, total_clips_used FROM orphee_metrics LIMIT 1")
      row = await cur.fetchone()
  if not row:
    return {"total_videos_created": 0, "total_duration_seconds": 0, "total_clips_used": 0}
  return dict(row)

# Routers
app.include_router(auth.router,  prefix="/auth",  tags=["auth"])
app.include_router(admin.router, prefix="/admin", tags=["admin"])
app.include_router(admin_clipper.router, prefix="/admin/clipper", tags=["admin", "clipper"])
app.include_router(admin_settings.router, prefix="/admin", tags=["admin", "settings"])
app.include_router(admin_storage.router, prefix="/admin/storage", tags=["admin", "storage"])
app.include_router(admin_user_content.router, prefix="/admin/users/{user_id}", tags=["admin"])
app.include_router(video.router, prefix="/jobs",  tags=["jobs"])
app.include_router(youtube.router, prefix="/youtube", tags=["youtube"])
app.include_router(clipper.router, prefix="/clipper", tags=["clipper"])
app.include_router(publication.router, prefix="/clipper", tags=["clipper"])
app.include_router(credit_costs.router, prefix="/clipper", tags=["clipper"])
app.include_router(offers.router, tags=["offers"])
app.include_router(montage.router, prefix="/montage", tags=["montage"])
app.include_router(montage_renders.router, prefix="/montage", tags=["montage"])
app.include_router(tracking.router, prefix="/tracking", tags=["tracking"])
app.include_router(projects.router, prefix="/projects", tags=["projects"])
app.include_router(videos.router, prefix="/videos", tags=["videos"])
app.include_router(shared.router, prefix="/shared", tags=["shared"])
app.include_router(user_settings.router, prefix="/me", tags=["me"])
app.include_router(account.router, prefix="/me", tags=["account"])
app.include_router(account.public, tags=["account"])
app.include_router(status.router, tags=["status"])
app.include_router(mail_assets.router, prefix="/mail-assets", tags=["mail-assets"])
