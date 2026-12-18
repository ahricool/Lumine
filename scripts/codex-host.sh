#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec uv run --frozen --env-file .env uvicorn --app-dir src lumine.codex_host:app \
  --host 127.0.0.1 --port 8311 --no-access-log --no-proxy-headers --timeout-graceful-shutdown 2
