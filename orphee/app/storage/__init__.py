"""Storage: paths, sizes, retention, space reservation and quotas. Only this package knows where and
how files are stored (docs/storage.md)."""
from . import fsops, paths

__all__ = ["fsops", "paths"]
