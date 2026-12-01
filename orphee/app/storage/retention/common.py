"""Purge results, deletion reasons and the protections shared by every purge."""
from dataclasses import dataclass, field
from datetime import datetime, timezone


ACTIVE_TASK_STATUSES = ("queued", "leased", "running")
TERMINAL_FAILED_TASK_STATUSES = ("failed", "cancelled")


# A file read by the user more recently than this is never deleted (download or playback under way).
DOWNLOAD_PROTECTION_MINUTES = 15


# Deletion reasons, logged and stored.
REASON_EXPIRED = "expired"


REASON_EMERGENCY = "disk_pressure"
REASON_ADMIN = "admin_purge"


@dataclass
class PurgeItem:
  kind: str                 # source_files | render | tmp | orphan
  entity_id: str
  path: str
  bytes: int
  reason: str


@dataclass
class PurgeResult:
  dry_run: bool
  items: list[PurgeItem] = field(default_factory=list)
  failures: list[str] = field(default_factory=list)

  @property
  def freed_bytes(self) -> int:
    return sum(item.bytes for item in self.items)

  def merge(self, other: "PurgeResult") -> "PurgeResult":
    self.items += other.items
    self.failures += other.failures
    return self

  def as_dict(self) -> dict:
    return {
      "dry_run": self.dry_run, "freed_bytes": self.freed_bytes, "count": len(self.items),
      "failures": self.failures,
      "items": [{"kind": i.kind, "id": i.entity_id, "path": i.path, "bytes": i.bytes, "reason": i.reason}
                for i in self.items],
    }


def _now() -> datetime:
  return datetime.now(timezone.utc)
