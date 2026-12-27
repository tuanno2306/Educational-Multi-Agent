#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

export NEXT_PUBLIC_API_BASE_URL="http://localhost:${BACKEND_PORT:-8001}"

cd "$ROOT_DIR/frontend"
exec npx next dev -p "${FRONTEND_PORT:-3001}"
