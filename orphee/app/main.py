import os

import psycopg
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from psycopg.rows import dict_row

from . import log_setup

log_setup.install("api")  # avant tout print() — voir log_setup.py (brief phase A, résistance, suite)

from . import clipper_store, job_store
from .config import DATABASE_URL
from .routers import (
  admin, admin_clipper, admin_settings, admin_storage, auth, clipper, credit_costs, montage, montage_renders, projects, publication, shared, tracking,
  user_settings, video, videos, youtube,
)
from .task_events import bus as task_event_bus

# Orphée — API de génération automatique de vidéos musicales
app = FastAPI(title="Orphée API", version="0.1.0")


@app.on_event("startup")
async def _recover_interrupted_on_startup():
  """job_store/clipper_store sont en mémoire : un redémarrage tue les tâches
  de fond en cours sans que la DB le sache (voir brief clipper, point 9)."""
  jobs_count = await job_store.db_recover_interrupted_jobs()
  sources_count = await clipper_store.db_recover_interrupted_sources()
  if jobs_count or sources_count:
    print(f"[startup] reprise : {jobs_count} job(s) et {sources_count} source(s) clipper repassés en failed")

  # Réveil SSE sur NOTIFY (brief phase A, point 6) — l'analyse tourne
  # maintenant dans un process worker séparé, ce canal LISTEN remplace le
  # polling fixe. Le worker/reaper/heartbeat vivent dans app/worker.py
  # (service Docker distinct), jamais dans ce process API.
  task_event_bus.start()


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

@app.get("/health")
def health():
  return {"status": "ok"}

@app.get("/metrics")
async def metrics():
  async with await psycopg.AsyncConnection.connect(DATABASE_URL, row_factory=dict_row) as conn:
    async with conn.cursor() as cur:
      await cur.execute("SELECT total_videos_created, total_duration_seconds, total_clips_used, money_earned FROM orphee_metrics LIMIT 1")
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
app.include_router(video.router, prefix="/jobs",  tags=["jobs"])
app.include_router(youtube.router, prefix="/youtube", tags=["youtube"])
app.include_router(clipper.router, prefix="/clipper", tags=["clipper"])
app.include_router(publication.router, prefix="/clipper", tags=["clipper"])
app.include_router(credit_costs.router, prefix="/clipper", tags=["clipper"])
app.include_router(montage.router, prefix="/montage", tags=["montage"])
app.include_router(montage_renders.router, prefix="/montage", tags=["montage"])
app.include_router(tracking.router, prefix="/tracking", tags=["tracking"])
app.include_router(projects.router, prefix="/projects", tags=["projects"])
app.include_router(videos.router, prefix="/videos", tags=["videos"])
app.include_router(shared.router, prefix="/shared", tags=["shared"])
app.include_router(user_settings.router, prefix="/me", tags=["me"])
