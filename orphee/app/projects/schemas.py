"""Request bodies of the projects API."""
from typing import Literal, Optional

from pydantic import BaseModel, Field, field_validator

# Same values as constants.TYPES / STEPS / STATUSES (a test keeps them in sync).
ProjectType = Literal["download", "montage", "clips_ai"]
ProjectStep = Literal["source", "selection", "montage", "launch", "done"]
ProjectStatus = Literal["active", "done", "archived"]


class AnalysisRange(BaseModel):
  start: float = Field(ge=0)
  end: float = Field(gt=0)


class SourceBody(BaseModel):
  """A source: the URL and what the front showed at `probe` time (title, channel, duration,
  thumbnail); `analysis_range` is the wanted AI analysis range (null = the whole video)."""
  url: Optional[str] = Field(None, min_length=1, max_length=2048)
  title: Optional[str] = Field(None, max_length=300)
  channel_name: Optional[str] = Field(None, max_length=200)
  duration_seconds: Optional[int] = Field(None, ge=0)
  thumbnail_url: Optional[str] = Field(None, max_length=2048)
  analysis_range: Optional[AnalysisRange] = None

  @field_validator("url", "thumbnail_url")
  @classmethod
  def _http_only(cls, value: Optional[str]) -> Optional[str]:
    if value is not None and not value.lower().startswith(("http://", "https://")):
      raise ValueError("Adresse http(s) attendue.")
    return value


class CreateProjectRequest(BaseModel):
  type: ProjectType
  title: Optional[str] = None
  source: Optional[SourceBody] = Field(None, description="First source (optional)")
  states: Optional[dict[str, dict]] = None
  scene: Optional[dict] = None


class PatchProjectRequest(BaseModel):
  title: Optional[str] = None
  type: Optional[ProjectType] = None
  step: Optional[ProjectStep] = None
  states: Optional[dict[str, Optional[dict]]] = Field(None, description="{step: state | null}; a state replaces the old one, null erases it")
  scene: Optional[dict] = Field(None, description="Scene draft (montage projects); null erases it")
  revision: Optional[int] = Field(None, ge=1, description="Revision the client knows: 409 if the project changed elsewhere")


class SelectionBody(BaseModel):
  source_id: str
  kind: Literal["range", "moment"]
  moment_id: Optional[str] = None
  label: Optional[str] = Field(None, max_length=200)
  segments: Optional[list[dict]] = None
  scene: Optional[dict] = None


class PatchSelectionRequest(BaseModel):
  segments: Optional[list[dict]] = None
  label: Optional[str] = Field(None, max_length=200)
  position: Optional[int] = Field(None, ge=0)
  scene: Optional[dict] = Field(None, description="The extract's montage; null erases it")
