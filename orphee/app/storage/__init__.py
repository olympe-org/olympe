"""Stockage : chemins, tailles, rétention, réservation d'espace, quotas.

Seul ce paquet connaît l'emplacement et le support des fichiers. Voir
orphee/docs/storage.md."""
from . import fsops, paths

__all__ = ["fsops", "paths"]
