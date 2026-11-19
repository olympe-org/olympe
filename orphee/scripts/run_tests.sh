#!/usr/bin/env bash
# Lance la suite de tests d'Orphée dans le conteneur olympe-orphee.
# À exécuter depuis la racine du dépôt :
#   ./orphee/scripts/run_tests.sh                      # toute la suite, en -q
#   ./orphee/scripts/run_tests.sh -q tests/test_tracking.py -k render
# Les arguments sont transmis tels quels à pytest (défaut : -q).
# Le code de l'app n'est PAS copié : il faut qu'il soit déjà dans l'image.
set -euo pipefail

CONTAINER="${ORPHEE_CONTAINER:-olympe-orphee}"
APP_DIR="/app"
SRC="orphee"

if [[ ! -d "$SRC/tests" ]]; then
  echo "Erreur : lance ce script depuis la racine du dépôt (dossier '$SRC/tests' introuvable)." >&2
  exit 2
fi
if [[ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null || true)" != "true" ]]; then
  echo "Erreur : le conteneur '$CONTAINER' n'est pas démarré." >&2
  exit 2
fi

# Copie propre (anciens fichiers supprimés, caches et métadonnées macOS exclus).
docker exec "$CONTAINER" rm -rf "$APP_DIR/tests" "$APP_DIR/docs"
COPYFILE_DISABLE=1 tar -C "$SRC" --exclude='__pycache__' --exclude='.pytest_cache' --exclude='.DS_Store' \
  -cf - tests pytest.ini docs requirements.txt requirements-dev.txt \
  | docker exec -i "$CONTAINER" tar -C "$APP_DIR" -xf -

# Dépendances de dev : seulement si pytest est absent.
if ! docker exec -w "$APP_DIR" "$CONTAINER" python -c "import pytest, pytest_asyncio" >/dev/null 2>&1; then
  echo "pytest absent du conteneur : installation de requirements-dev.txt…"
  docker exec -w "$APP_DIR" "$CONTAINER" pip install --no-cache-dir -r requirements-dev.txt
fi

if [[ $# -eq 0 ]]; then
  set -- -q
fi
exec docker exec -w "$APP_DIR" -e PYTHONDONTWRITEBYTECODE=1 "$CONTAINER" python -m pytest "$@"
