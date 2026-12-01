"""Patching a name of a package split into submodules (clipper_store, task_queue, email, retention)."""
import pkgutil
import sys

_MISSING = object()


def patch_package(monkeypatch, module, name, value, **kwargs):
  """Replaces `name` wherever the package uses it: on `module` and in every submodule bound to the
  same object (or, for a name the package does not re-export, in every submodule that has it).
  On a plain module this is `monkeypatch.setattr`."""
  submodules = [sys.modules[f"{module.__name__}.{info.name}"] for info in pkgutil.iter_modules(getattr(module, "__path__", []))
                if f"{module.__name__}.{info.name}" in sys.modules]
  original = getattr(module, name, _MISSING)
  if original is _MISSING:
    targets = [m for m in submodules if hasattr(m, name)] or [module]
  else:
    targets = [module] + [m for m in submodules if getattr(m, name, _MISSING) is original]
  for target in targets:
    monkeypatch.setattr(target, name, value, **kwargs)
