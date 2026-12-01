#!/bin/sh
set -e

# ROLE=worker runs the queue worker from the same image; the default role is the API.
if [ "${ROLE:-api}" = "worker" ]; then
  exec python -m app.worker
fi

exec uvicorn app.main:app \
  --host "${UVICORN_HOST}" \
  --port "${UVICORN_PORT}" \
  --proxy-headers \
  --forwarded-allow-ips='*' \
  --log-level "${UVICORN_LOG_LEVEL}"
