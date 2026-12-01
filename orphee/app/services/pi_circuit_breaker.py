"""Circuit breaker of the residential proxy, shared by the clipper and plain downloads: they use the
same physical proxy, so one breaker must see the failures of both."""
import re

from .. import task_queue
from ..config import PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS, PI_CIRCUIT_BREAKER_OPEN_SECONDS
from .email import send_pi_circuit_breaker_alert

# Failures of the proxy itself. Other download errors must never feed the breaker.
PI_CONNECTIVITY_ERROR_PATTERN = re.compile(
  r"\b(403|429)\b|connection refused|socks\w*|timed? ?out", re.IGNORECASE,
)


async def record_pi_download_outcome(apply_proxy: bool, ok: bool, error_message: str | None = None) -> None:
  """Feeds the shared breaker; no-op for a download without the proxy. One admin e-mail per opening."""
  if not apply_proxy:
    return
  if ok:
    await task_queue.circuit_breaker_record_success(task_queue.RESOURCE_PI_DOWNLOAD)
    return
  if not PI_CONNECTIVITY_ERROR_PATTERN.search(error_message or ""):
    return
  result = await task_queue.circuit_breaker_record_failure(task_queue.RESOURCE_PI_DOWNLOAD)
  if result["just_opened"] and await task_queue.circuit_breaker_should_alert(
    task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_ALERT_DEDUP_SECONDS,
  ):
    await send_pi_circuit_breaker_alert(task_queue.RESOURCE_PI_DOWNLOAD, PI_CIRCUIT_BREAKER_OPEN_SECONDS)
