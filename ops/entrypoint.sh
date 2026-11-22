#!/bin/sh
set -eu

PORT="${PORT:-4900}"
CERT="${ARDUBOY_TLS_CERTFILE:-}"
KEY="${ARDUBOY_TLS_KEYFILE:-}"

if [ -n "$CERT" ] && [ -n "$KEY" ] && [ -f "$CERT" ] && [ -f "$KEY" ] &&
   [ -r "$CERT" ] && [ -r "$KEY" ]; then
  echo "Starting uvicorn with TLS on port $PORT"
  exec uvicorn server.main:app --host 0.0.0.0 --port "$PORT" \
    --ssl-certfile "$CERT" --ssl-keyfile "$KEY"
fi

if [ -n "$CERT" ] || [ -n "$KEY" ]; then
  echo "TLS certificate or key is missing/unreadable; starting without TLS" >&2
fi

exec uvicorn server.main:app --host 0.0.0.0 --port "$PORT"
