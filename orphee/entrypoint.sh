#!/bin/sh
set -e

# ROLE=worker : service de file (brief phase A) — même image, même code,
# juste un point d'entrée différent. Défaut "api" : comportement inchangé
# pour le service orphee existant.
if [ "${ROLE:-api}" = "worker" ]; then
  exec python -m app.worker
fi

exec uvicorn app.main:app \
  --host "${UVICORN_HOST}" \
  --port "${UVICORN_PORT}" \
  --proxy-headers \
  --forwarded-allow-ips='*' \
  --log-level "${UVICORN_LOG_LEVEL}"
