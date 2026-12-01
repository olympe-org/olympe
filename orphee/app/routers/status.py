"""Public status page (`GET /status`, cached) and the admin's incidents."""
import asyncio
import time
import uuid
from datetime import datetime
from typing import Literal, Optional

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict, Field

from .. import config, service_status
from ..api_models import ApiModel
from ..http_errors import api_error
from .admin import require_admin

router = APIRouter()

IncidentStatus = Literal["investigating", "identified", "monitoring", "resolved"]
State = Literal["operational", "degraded", "down", "unknown"]
Component = Literal["api", "queue", "analysis", "render", "download", "storage"]


class DayOut(ApiModel):
  date: str
  state: State
  availability: Optional[float] = None


class ServiceOut(ApiModel):
  id: str
  name: str
  state: State
  checked_at: Optional[datetime] = None
  availability_30d: Optional[float] = None
  days: list[DayOut]


class DurationOut(ApiModel):
  id: str
  name: str
  average_seconds: Optional[float] = None
  sample_size: int


class UpdateOut(ApiModel):
  status: IncidentStatus
  message: str
  created_at: datetime


class IncidentOut(ApiModel):
  id: str
  title: str
  impact: Literal["minor", "major"]
  components: list[str]
  status: IncidentStatus
  created_at: datetime
  resolved_at: Optional[datetime] = None
  updates: list[UpdateOut]


class IncidentLists(ApiModel):
  current: list[IncidentOut]
  past: list[IncidentOut]


class StatusOut(ApiModel):
  state: State
  generated_at: datetime
  history_days: int
  services: list[ServiceOut]
  task_durations: list[DurationOut]
  queue_length: int
  incidents: IncidentLists


class IncidentBody(BaseModel):
  model_config = ConfigDict(extra="forbid")
  title: str = Field(min_length=3, max_length=150)
  impact: Literal["minor", "major"] = "minor"
  components: list[Component] = []
  status: IncidentStatus = "investigating"
  message: str = Field(min_length=3, max_length=2000)


class UpdateBody(BaseModel):
  model_config = ConfigDict(extra="forbid")
  status: IncidentStatus
  message: str = Field(min_length=3, max_length=2000)


_cache: dict = {}
_lock = asyncio.Lock()


def clear_cache() -> None:
  _cache.clear()


@router.get("/status", response_model=StatusOut)
async def get_status():
  """Public, no authentication, cached STATUS_CACHE_SECONDS."""
  async with _lock:
    if _cache and time.monotonic() - _cache["at"] < config.STATUS_CACHE_SECONDS:
      return _cache["view"]
    try:
      view = await service_status.public_view()
    except Exception as e:  # noqa: BLE001 - never an internal message on a public page
      print(f"[status] page illisible : {e}")
      raise api_error(503, "STATUS_UNAVAILABLE", "L'état du service est momentanément indisponible.")
    _cache.update(at=time.monotonic(), view=view)
    return view


@router.post("/admin/incidents", status_code=201, response_model=IncidentOut, tags=["admin"])
async def create_incident(body: IncidentBody, _: dict = Depends(require_admin)):
  created = await service_status.create_incident(body.title, body.impact, body.components, body.status, body.message)
  clear_cache()
  return created


@router.post("/admin/incidents/{incident_id}/updates", response_model=IncidentOut, tags=["admin"])
async def update_incident(incident_id: uuid.UUID, body: UpdateBody, _: dict = Depends(require_admin)):
  """A follow-up message; `status: "resolved"` closes the incident."""
  outcome = await service_status.add_update(str(incident_id), body.status, body.message)
  if outcome is None:
    raise api_error(404, "INCIDENT_NOT_FOUND", "Incident introuvable.")
  if outcome == "closed":
    raise api_error(409, "INCIDENT_CLOSED", "Cet incident est déjà clos.")
  clear_cache()
  return await service_status.incident(str(incident_id))
