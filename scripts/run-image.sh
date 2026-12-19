#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# Older deploy.sh versions pass "external" after updating the checkout.
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != external ) ]]; then
  echo "Usage: bash scripts/run-image.sh [external]，请在 .env 中配置 LUMINE_PROVIDER。" >&2
  exit 2
fi

if [[ ! -f .env ]]; then
  echo "请先复制 .env.example 为 .env 并填写配置。" >&2
  exit 1
fi
if [[ -r /etc/ssh/ssh_host_ed25519_key.pub ]]; then
  LOCAL_SSH_HOST_KEY=$(cat /etc/ssh/ssh_host_ed25519_key.pub)
  export LOCAL_SSH_HOST_KEY
fi

compose=(docker compose)
revision=$(git rev-parse HEAD)
repository=ghcr.io/ahricool/lumine
export LUMINE_IMAGE="$repository:sha-$revision"
echo "拉取 $LUMINE_IMAGE"
"${compose[@]}" pull lumine

# Inspect and run the registry digest, even if a concurrent pull changes the tag.
digests=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$LUMINE_IMAGE")
pinned=""
while IFS= read -r ref; do
  if [[ "$ref" == "$repository@"* && ${ref#*@} =~ ^sha256:[0-9a-f]{64}$ ]]; then
    pinned=$ref
    break
  fi
done <<< "$digests"
if [[ -z "$pinned" ]]; then
  echo "找不到 Lumine 的 GHCR 镜像摘要，已停止部署。" >&2
  exit 1
fi
label=$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$pinned")
if [[ "$label" != "$revision" ]]; then
  echo "镜像 revision 与 $revision 不一致，已停止部署。" >&2
  exit 1
fi
export LUMINE_IMAGE="$pinned"
# Check the mounted .env with the verified image before replacing the app.
"${compose[@]}" run --rm --no-deps --pull never -T lumine .venv/bin/python -c '
from lumine.model import Agent
import os
error = Agent().config_error
if os.getenv("LUMINE_ALLOW_UNCONFIGURED_DEFAULT", "false").lower() != "true":
    raise SystemExit(error)
'
# Preflight the optional SG route before touching the database.
python3 scripts/network.py
"${compose[@]}" pull postgres
"${compose[@]}" up -d --no-build --pull never --wait postgres
# A failed migration must leave the running application in place.
"${compose[@]}" run --rm --no-deps --pull never -T lumine .venv/bin/alembic upgrade head
python3 scripts/network.py "${compose[@]}" up -d --no-deps --no-build --pull never --force-recreate --wait lumine
echo "已部署 $LUMINE_IMAGE"
"${compose[@]}" port lumine 8000
