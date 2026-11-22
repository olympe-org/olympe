"""Project vocabulary (see orphee/docs/projects.md)."""

TYPES = ("download", "montage", "clips_ai")
STEPS = ("source", "selection", "montage", "launch", "done")
STEP_DONE = "done"

ACTIVE, DONE, ARCHIVED = "active", "done", "archived"
STATUSES = (ACTIVE, DONE, ARCHIVED)

KIND_RANGE, KIND_MOMENT = "range", "moment"
SELECTION_KINDS = (KIND_RANGE, KIND_MOMENT)

# Why a selection was set aside (it is marked, never deleted).
DISCARD_SOURCE_CHANGED = "source_changed"
DISCARD_SOURCE_REMOVED = "source_removed"
DISCARD_USER = "user"

# Schema version of the per-step states. The client sends it back and the server checks it:
# bump it when the shape of a state changes, and migrate old states in `states.upgrade_state`.
STATE_SCHEMA_VERSION = 1

# Error codes (documented in docs/error_catalogue.md; HTTP statuses live in http_errors.py).
PROJECT_NOT_FOUND = "PROJECT_NOT_FOUND"
PROJECT_INVALID = "PROJECT_INVALID"
PROJECT_ARCHIVED = "PROJECT_ARCHIVED"
PROJECT_LIMIT_REACHED = "PROJECT_LIMIT_REACHED"
PROJECT_REVISION_CONFLICT = "PROJECT_REVISION_CONFLICT"
PROJECT_CONFIRMATION_REQUIRED = "PROJECT_CONFIRMATION_REQUIRED"

# A project is never without a name: these are used when it has no source to take one from.
DEFAULT_TITLES = {"download": "Nouveau téléchargement", "montage": "Nouveau montage", "clips_ai": "Clips IA"}

# Type changes allowed "when they make sense":
# - from a download's selection, "mount this passage" turns it into a montage;
# - from AI moments, "download the raw extracts" turns it into a download (no montage).
TYPE_TRANSITIONS = {"download": {"montage"}, "clips_ai": {"download"}, "montage": set()}
