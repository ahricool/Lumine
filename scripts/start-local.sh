#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/models
model=data/models/qwen.gguf
digest=74a4da8c9fdbcd15bd1f6d01d621410d31c6fc00986f5eb687824e7b93d7a9db
url=https://huggingface.co/Qwen/Qwen2.5-0.5B-Instruct-GGUF/resolve/9217f5db79a29953eb74d5343926648285ec7e67/qwen2.5-0.5b-instruct-q4_k_m.gguf
verify() {
  if command -v sha256sum >/dev/null; then
    echo "$digest  $1" | sha256sum -c -
  else
    echo "$digest  $1" | shasum -a 256 -c -
  fi
}
if [[ ! -f "$model" ]]; then
  curl --fail --location --retry 3 "$url" --output "$model.part"
  verify "$model.part"
  mv "$model.part" "$model"
else
  verify "$model"
fi
export LUMINE_MODEL=qwen2.5-0.5b-instruct
export LUMINE_BASE_URL=http://model:8080/v1
export LUMINE_MODEL_REVISION="$digest"
export LUMINE_API_KEY=''
docker compose --profile local up --build -d --wait
docker compose port lumine 8000
