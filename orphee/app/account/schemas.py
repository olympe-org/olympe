"""Request and response bodies of the account routes."""
from datetime import datetime
from typing import Literal, Optional
from pydantic import BaseModel, ConfigDict, Field
from ..api_models import ApiModel


class Body(BaseModel):
  model_config = ConfigDict(extra="forbid")


class AccessRequestBody(Body):
  email: str
  link: Optional[str] = Field(None, max_length=500)


class AccessRequestOut(ApiModel):
  email: str
  requested_at: datetime


class ForgotBody(Body):
  email: str


class ResetBody(Body):
  token: str = Field(min_length=10, max_length=200)
  new_password: str


class PasswordBody(Body):
  current_password: str
  new_password: str


class ProfileBody(Body):
  display_name: Optional[str] = Field(None, max_length=60)


class EmailBody(Body):
  email: str
  password: str


class ConfirmBody(Body):
  token: str = Field(min_length=10, max_length=200)


class DeleteBody(Body):
  password: str


class MessageOut(ApiModel):
  message: str


class TokenOut(ApiModel):
  access_token: str
  token_type: str = "bearer"


class ProfileOut(ApiModel):
  username: str
  display_name: Optional[str] = None
  email: Optional[str] = None
  password_changed_at: Optional[datetime] = None


class SessionOut(ApiModel):
  id: str
  user_agent: Optional[str] = None
  created_at: datetime
  last_seen_at: datetime
  current: bool


class SessionsOut(ApiModel):
  items: list[SessionOut]
  # False when this request's token predates sessions: it is signed in but not listed.
  current_listed: bool


class ExportError(ApiModel):
  code: str
  message: str
  action: str


class ExportOut(ApiModel):
  id: str
  status: Literal["queued", "preparing", "ready", "failed", "expired"]
  requested_at: datetime
  ready_at: Optional[datetime] = None
  expires_at: Optional[datetime] = None
  size_bytes: Optional[int] = None
  estimated_size_bytes: Optional[int] = None
  progress: Optional[float] = None
  error: Optional[ExportError] = None


class DataExportBody(BaseModel):
  model_config = ConfigDict(extra="forbid")
  password: str


class DownloadUrlOut(ApiModel):
  url: str
  expires_at: datetime


class ExportState(ApiModel):
  request: Optional[ExportOut] = None


class MovementOut(ApiModel):
  id: str
  action: str
  label: str
  detail: Optional[str] = None
  credits: int
  balance_after: Optional[int] = None
  created_at: datetime


class MovementsOut(ApiModel):
  total: int
  items: list[MovementOut]


class VideosCreated(ApiModel):
  total: int
  pinned: int


class ClipsStats(ApiModel):
  clips: int
  moments_found: int


class MontageStats(ApiModel):
  total: int
  compilations: int
  rankings: int


class CountStats(ApiModel):
  total: int


class AnalysisStats(ApiModel):
  count: int
  analyzed_seconds: float


class ClipDurations(ApiModel):
  total_seconds: float
  average_seconds: Optional[float] = None


class SubtitleStats(ApiModel):
  clips: int
  languages: int


class StorageStats(ApiModel):
  clips_bytes: int
  montages_bytes: int
  downloads_bytes: int


class StatsOut(ApiModel):
  period: str
  videos_created: VideosCreated
  clips_ai: ClipsStats
  montages: MontageStats
  downloads: CountStats
  analyses: AnalysisStats
  clips_duration: ClipDurations
  credits_used: int
  subtitles: SubtitleStats
  storage: StorageStats


class ActivityDay(ApiModel):
  date: str
  clips: int
  montages: int
  downloads: int
  analyses: int


class ActivityOut(ApiModel):
  days: int
  timezone: str
  series: list[ActivityDay]


class AdminAccessRequest(AccessRequestOut):
  id: str
  link: Optional[str] = None


class AdminAccessRequests(ApiModel):
  total: int
  items: list[AdminAccessRequest]
