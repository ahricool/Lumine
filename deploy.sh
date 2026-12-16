#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

if [[ $# -gt 1 || ( $# -eq 1 && "$1" != --external ) ]]; then
  echo "Usage: bash deploy.sh [--external]" >&2
  exit 2
fi
if [[ "$(git branch --show-current)" != main || -n "$(git status --porcelain)" ]]; then
  echo "请从干净的 main 分支部署。" >&2
  exit 1
fi
git pull --ff-only origin main
if [[ "$(git rev-parse HEAD)" != "$(git rev-parse FETCH_HEAD)" ]]; then
  echo "本地提交与远端 main 不一致，已停止部署。" >&2
  exit 1
fi

# Execute the freshly updated deployment code from disk.
if [[ ${1:-} == --external ]]; then
  exec bash scripts/run-image.sh external
fi
exec bash scripts/start-local.sh
