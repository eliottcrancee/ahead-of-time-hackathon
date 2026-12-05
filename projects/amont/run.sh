#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

HOST="${AMONT_HOST:-127.0.0.1}"
PORT="${AMONT_PORT:-8000}"
WEB_MODE="${AMONT_WEB_MODE:-alternate}"

for arg in "$@"; do
  case "$arg" in
    --active-ouragan)
      WEB_MODE="hurricane"
      ;;
    -h|--help)
      echo "Usage: ./run.sh [--active-ouragan]"
      echo "  --active-ouragan   Force agent_worker en mode hurricane (bulletin Ouragan Atlas dès la 1re alerte)"
      exit 0
      ;;
    *)
      echo "Option inconnue: $arg" >&2
      echo "Usage: ./run.sh [--active-ouragan]" >&2
      exit 1
      ;;
  esac
done

mkdir -p logs

if [[ "${AMONT_NO_RESET:-0}" != "1" ]]; then
  echo "[amont] Resetting ClickHouse tables: observations, predictions, alerts, prescriptions ..."
  uv run python -c "
from amont.ingest_hai import get_client
c = get_client()
for t in ('observations', 'predictions', 'alerts', 'prescriptions'):
    c.command(f'TRUNCATE TABLE IF EXISTS {t}')
c.close()
print('[amont] Tables reset to 0.')
"
fi

cleanup() {
  echo ""
  echo "[amont] Stopping server and agent worker..."
  kill "${SERVER_PID:-}" "${WORKER_PID:-}" 2>/dev/null || true
  wait "${SERVER_PID:-}" "${WORKER_PID:-}" 2>/dev/null || true
  echo "[amont] Stopped."
}
trap cleanup INT TERM EXIT

echo "[amont] Starting FastAPI + Timestral server on http://${HOST}:${PORT} ..."
uv run uvicorn amont.server:app --host "$HOST" --port "$PORT" &
SERVER_PID=$!

echo "[amont] Starting Mistral Large 4 + Langfuse agent worker (mode=${WEB_MODE}) ..."
uv run python -m amont.agent_worker --mode "$WEB_MODE" --poll-sec 3 &
WORKER_PID=$!

echo "[amont] Running!"
echo "  - UI Opérateur       : http://${HOST}:${PORT}/ (ou /operator)"
echo "  - API / Health       : http://${HOST}:${PORT}/health"
echo "  - Live Status        : http://${HOST}:${PORT}/status"
echo "  - Prescriptions HITL : http://${HOST}:${PORT}/prescriptions"
echo "  - Hurricane Bulletin : http://${HOST}:${PORT}/news/hurricane-alert"
echo "  - Logs               : logs/server.log & logs/agent_worker.log"
echo "  - Flux temps réel    : lance ./live.sh dans un autre terminal"
echo "Press Ctrl+C to stop both."

wait "$SERVER_PID" "$WORKER_PID"
