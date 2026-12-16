#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

compose=(docker compose)
services=(lumine)
case "${1:-}" in
  local)
    compose+=(--profile local)
    services+=(model)
    ;;
  external)
    # Validate the Compose environment (including .env) without logging its contents.
    if ! "${compose[@]}" config --environment | grep -E '^LUMINE_BASE_URL=https?://[^[:space:]]+' >/dev/null; then
      echo "外部模型部署需要在 .env 或环境中配置 LUMINE_BASE_URL。" >&2
      exit 1
    fi
    ;;
  *) echo "Usage: bash scripts/run-image.sh local|external" >&2; exit 2 ;;
esac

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
if [[ "$1" == local ]]; then
  "${compose[@]}" pull --policy missing model
fi
"${compose[@]}" up -d --no-build --pull never --wait "${services[@]}"
echo "已部署 $LUMINE_IMAGE"
"${compose[@]}" port lumine 8000
