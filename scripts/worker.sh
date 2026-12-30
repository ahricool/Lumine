#!/bin/sh
# Invoked from a dedicated checkout. Keep the configuration on stdin until launch.
set -eu
umask 077
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"
if [ "$#" -eq 0 ]; then
    revision=$(git rev-parse HEAD)
    exec ".worker-releases/$revision/venv/bin/python" -I scripts/launch_worker.py "$revision" --restart
fi
[ "$(git rev-parse HEAD)" = "$1" ] || exit 22
if ! command -v uv >/dev/null; then
    installer=$(mktemp) || exit 23
    trap 'rm -f "$installer"' EXIT
    curl -fsSL --max-time 60 https://astral.sh/uv/0.9.26/install.sh -o "$installer" &&
        UV_NO_MODIFY_PATH=1 UV_INSTALL_DIR="$HOME/.local/bin" sh "$installer" </dev/null || exit 23
    rm -f "$installer"
    trap - EXIT
fi
# Keep a live Worker's helpers intact until the new environment is ready.
release=".worker-releases/$1"
mkdir -p "$release" || exit 24
cp src/lumine/worker.py src/lumine/probe.py src/lumine/codex_host.py src/lumine/project_tools.py src/lumine/project_codex.py src/lumine/cli_turn.py src/lumine/native_cli.py src/lumine/native_turn.py src/lumine/model_options.py src/lumine/slash.py "$release/" || exit 24
# uv installs Python automatically if the requested interpreter is absent.
uv venv --relocatable --allow-existing --python 3.13 "$release/venv" </dev/null &&
    uv pip install --python "$release/venv/bin/python" 'websockets==16.1.1' </dev/null || exit 24
exec "$release/venv/bin/python" -I scripts/launch_worker.py "$1"
