#!/usr/bin/env bash
# Runs Orphée's test suite inside the olympe-orphee container.
# Run it from the repository root:
#   ./orphee/scripts/run_tests.sh                      # whole suite, -q
#   ./orphee/scripts/run_tests.sh -q tests/test_tracking.py -k render
# Arguments are passed to pytest as is (default: -q).
# The tests NEVER run on the application's database (they wipe whole tables): `<database>_test` is
# dropped and rebuilt from athena/initdb at each run. Paid and mail API keys are emptied.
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
# The migrations, where the tests expect them (/athena, next to /app).
docker exec "$CONTAINER" sh -c 'rm -rf /athena && mkdir -p /athena'
COPYFILE_DISABLE=1 tar -C athena --exclude='.DS_Store' -cf - initdb initdb_down \
  | docker exec -i "$CONTAINER" tar -C /athena -xf -

# Development dependencies, only if pytest is missing.
if ! docker exec -w "$APP_DIR" "$CONTAINER" python -c "import pytest, pytest_asyncio" >/dev/null 2>&1; then
  echo "pytest absent du conteneur : installation de requirements-dev.txt…"
  docker exec -w "$APP_DIR" "$CONTAINER" pip install --no-cache-dir -r requirements-dev.txt
fi

if [[ $# -eq 0 ]]; then
  set -- -q
fi
# Exported rather than written on the command line: the URL holds the database password.
DATABASE_URL="$(docker exec -w "$APP_DIR" "$CONTAINER" python tests/prepare_test_db.py)"
export DATABASE_URL
exec docker exec -w "$APP_DIR" -e DATABASE_URL -e PYTHONDONTWRITEBYTECODE=1 \
  -e OPENAI_API_KEY= -e GEMINI_API_KEY= -e RESEND_API_KEY= "$CONTAINER" python -m pytest "$@"
