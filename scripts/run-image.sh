#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."

# Older deploy.sh versions pass "external" after updating the checkout.
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != external ) ]]; then
  echo "Usage: bash scripts/run-image.sh [external]，请在 .env 中配置 LUMINE_PROVIDER。" >&2
  exit 2
fi

compose=(docker compose)
# Check the resolved environment without echoing credentials.
if ! "${compose[@]}" config --environment | awk '
  /^LUMINE_PROVIDER=/ { provider = substr($0, index($0, "=")+1) }
  /^LUMINE_API_KEY=[^[:space:]]+$/ { key = 1 }
  /^LUMINE_CODEX_TOKEN=[a-f0-9A-F]+$/ { token = length($0) == length("LUMINE_CODEX_TOKEN=") + 64 }
  /^LUMINE_BASE_URL=/ { invalid_url = $0 !~ /^LUMINE_BASE_URL=https?:\/\/[^[:space:]]+$/ }
  END {
    if (provider == "codex") exit !token
    exit !((provider == "api" || provider == "") && key && !invalid_url)
  }'; then
  echo "请检查 .env 中的 LUMINE_PROVIDER 及对应的 API 密钥、服务地址或 Codex 令牌。" >&2
  exit 1
fi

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
"${compose[@]}" up -d --no-build --pull never --wait lumine
echo "已部署 $LUMINE_IMAGE"
"${compose[@]}" port lumine 8000
