#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

DELAY="${AMONT_DELAY:-60}"
CONTEXT_SECONDS="${AMONT_CONTEXT_SECONDS:-3600}"
SPLIT="${AMONT_SPLIT:-test1}"

ARGS=()
[[ " $* " == *" --delay "* ]] || ARGS+=(--delay "$DELAY")
[[ " $* " == *" --context-seconds "* ]] || ARGS+=(--context-seconds "$CONTEXT_SECONDS")
[[ " $* " == *" --split "* ]] || ARGS+=(--split "$SPLIT")

echo "[amont-live] Streaming HAI -> ClickHouse observations (1 Hz) ..."
echo "  - Options : ${ARGS[*]} $*"
echo "Press Ctrl+C to stop."

exec uv run python -m amont.replay_live "${ARGS[@]}" "$@"
