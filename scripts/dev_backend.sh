#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

# Ghi đè biến môi trường (để trống Supabase Storage/Qdrant) để tách hẳn khỏi dịch vụ thật trong .env khi chạy cục bộ.
export SUPABASE_DB_URL="postgresql://eduagent:eduagent@127.0.0.1:5434/eduagent"
export SUPABASE_URL=""
export SUPABASE_SECRET_KEY=""
export LOCAL_STORAGE_DIR="output/dev-storage"
export QDRANT_URL=""
export QDRANT_API_KEY=""
export APP_ENV="development"
export CORS_ORIGINS="http://localhost:3001,http://127.0.0.1:3001"

docker compose -f compose.dev.yaml up -d --wait
(cd "$ROOT_DIR/backend" && "$ROOT_DIR/.venv/bin/python" -m app.migrate)

exec "$ROOT_DIR/.venv/bin/python" -m uvicorn app.main:app \
  --app-dir backend \
  --host 127.0.0.1 \
  --port "${BACKEND_PORT:-8001}" \
  --reload \
  --reload-dir backend/app
