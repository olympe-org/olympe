#!/usr/bin/env bash
# Runs Orphée's test suite inside the olympe-orphee container.
# Run it from the repository root:
#   ./orphee/scripts/run_tests.sh                      # whole suite, -q
#   ./orphee/scripts/run_tests.sh -q tests/test_tracking.py -k render
# Arguments are passed to pytest as is (default: -q).
# The application code is NOT copied: it must already be in the image.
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

# Clean copy: old files removed, caches and macOS metadata excluded.
docker exec "$CONTAINER" rm -rf "$APP_DIR/tests" "$APP_DIR/docs"
COPYFILE_DISABLE=1 tar -C "$SRC" --exclude='__pycache__' --exclude='.pytest_cache' --exclude='.DS_Store' \
  -cf - tests pytest.ini docs requirements.txt requirements-dev.txt \
  | docker exec -i "$CONTAINER" tar -C "$APP_DIR" -xf -

# Development dependencies, only if pytest is missing.
if ! docker exec -w "$APP_DIR" "$CONTAINER" python -c "import pytest, pytest_asyncio" >/dev/null 2>&1; then
  echo "pytest absent du conteneur : installation de requirements-dev.txt…"
  docker exec -w "$APP_DIR" "$CONTAINER" pip install --no-cache-dir -r requirements-dev.txt
fi

if [[ $# -eq 0 ]]; then
  set -- -q
fi
exec docker exec -w "$APP_DIR" -e PYTHONDONTWRITEBYTECODE=1 "$CONTAINER" python -m pytest "$@"
