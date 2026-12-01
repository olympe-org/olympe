"""Vocabulary of "My videos" (see orphee/docs/storage.md and projects.md)."""

KIND_RENDER, KIND_DOWNLOAD = "render", "download"

# Displayed status <-> `file_state` in the database. `ready` means the file is on the server.
STATUS_TO_FILE_STATE = {"ready": "available", "expired": "expired", "evicted": "evicted", "deleted": "deleted"}
FILE_STATE_TO_STATUS = {state: status for status, state in STATUS_TO_FILE_STATE.items()}
STATUSES = tuple(STATUS_TO_FILE_STATE)

# Share link durations (see videos/shares.py); "until_file_expires" lasts as long as the file does.
SHARE_DURATIONS = ("24h", "48h", "7d", "until_file_expires")
DEFAULT_SHARE_DURATION = "48h"

PIN_LIMIT_REACHED = "PIN_LIMIT_REACHED"
VIDEO_NOT_FOUND = "VIDEO_NOT_FOUND"
VIDEO_NOT_READY = "VIDEO_NOT_READY"
VIDEO_REPLACED = "VIDEO_REPLACED"
REGENERATION_IN_PROGRESS = "REGENERATION_IN_PROGRESS"
SHARE_LINK_INVALID = "SHARE_LINK_INVALID"
SHARE_VIDEO_UNAVAILABLE = "SHARE_VIDEO_UNAVAILABLE"
