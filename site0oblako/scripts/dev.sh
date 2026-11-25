#!/usr/bin/env bash
# Локальный запуск: FastAPI на :8000 + Caddy на :8080.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ ! -x .venv/bin/uvicorn ]; then
  echo "Нет .venv. Выполните: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
  exit 1
fi

if [ ! -x .bin/caddy ]; then
  echo "Нет .bin/caddy. Скачайте бинарник Caddy или установите caddy в PATH." >&2
  exit 1
fi

.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload &
APP_PID=$!

.bin/caddy run --config Caddyfile &
CADDY_PID=$!

cleanup() {
  kill "$APP_PID" "$CADDY_PID" 2>/dev/null || true
  wait "$APP_PID" "$CADDY_PID" 2>/dev/null || true
}
trap cleanup INT TERM EXIT

echo
echo "  облако: http://localhost:8080"
echo "  API:    http://localhost:8000/healthz"
echo

wait
