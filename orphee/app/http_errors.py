"""One place that turns a business error (`ClipperError`) into an HTTP response.

Every router raises the same `{code, message, action?}` body; the status code
comes from the single table below, so a code never means two different things."""
from typing import Optional

from fastapi import HTTPException

from .services.clipper_errors import ClipperError

STATUS_BY_CODE = {
  # Source and analysis
  "SOURCE_PRIVATE": 422,
  "SOURCE_UNSUPPORTED": 422,
  "SOURCE_UNAVAILABLE": 422,
  "SOURCE_FILE_CORRUPT": 422,
  "RANGE_REQUIRED": 422,
  "VIDEO_TOO_LONG": 422,
  "PLATFORM_BLOCKED": 502,
  "RANGE_UNSUPPORTED_PLATFORM": 502,
  "QUOTA_EXCEEDED": 429,
  "AI_UNAVAILABLE": 503,
  "PROVIDER_BILLING_EXHAUSTED": 503,
  "BUDGET_CAP_REACHED": 503,
  "INTERNAL": 500,
  # Montage
  "SCENE_INVALID": 422,
  "RENDERS_DISABLED": 503,
  "RENDER_LIMIT_REACHED": 429,
  "RENDER_FAILED": 500,
  # Projects
  "PROJECT_NOT_FOUND": 404,
  "PROJECT_INVALID": 422,
  "PROJECT_ARCHIVED": 409,
  "PROJECT_LIMIT_REACHED": 409,
  "PROJECT_REVISION_CONFLICT": 409,
  "PROJECT_CONFIRMATION_REQUIRED": 409,
  # YouTube search and publication texts
  "SEARCH_UNAVAILABLE": 503,
  "SEARCH_LIMIT_REACHED": 429,
  "PUBLICATION_INVALID": 422,
}


def http_error(error: ClipperError) -> HTTPException:
  """The HTTP exception for `error`; unknown codes are a 500.

  An error that knows how long to wait (`retry_after_seconds`) also sets `Retry-After`."""
  retry_after = getattr(error, "retry_after_seconds", None)
  headers: Optional[dict] = {"Retry-After": str(retry_after)} if retry_after else None
  return HTTPException(status_code=STATUS_BY_CODE.get(error.code, 500), detail=error.to_dict(), headers=headers)


def api_error(status: int, code: str, message: str, /, **extra) -> HTTPException:
  """An HTTP error with the standard `{code, message, ...extra}` body, for routes that raise
  a code of their own without going through a `ClipperError`."""
  return HTTPException(status_code=status, detail={"code": code, "message": message, **extra})
