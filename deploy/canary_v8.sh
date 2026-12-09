#!/usr/bin/env bash
# Start the frozen v8 live canary. This is NOT a paper launch.
#
#   RUN_DIR=/path/to/new/canary ENV_FILE=/path/to/.env bash deploy/canary_v8.sh
#
# Every strategy and live limit comes from --preset canary-v8 in
# src/stream_migrate_lane.py, which is pinned to
# docs/V8_LIVE_CANARY_PREREGISTRATION.md by tests. The operator supplies only
# the run directory. The preset still requires --execute and
# LIVE_TRADING_ENABLED=1 in the env file, so this script cannot arm itself.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -z "${RUN_DIR:-}" ]]; then
  echo "canary_v8: set RUN_DIR to a NEW directory (never the frozen paper sample)" >&2
  exit 2
fi

case "$RUN_DIR" in
  *stream_migrate_v8_firstprint05_20261206* | *stream_migrate_v8_panel*)
    echo "canary_v8: refusing a paper run directory: $RUN_DIR" >&2
    exit 2
    ;;
esac

if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  PY="$(command -v python)"
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

exec "$PY" "$ROOT/src/stream_migrate_lane.py" \
  --run-dir "$RUN_DIR" \
  --env-file "${ENV_FILE:-$ROOT/.env}" \
  --preset canary-v8 \
  --execute \
  --notify \
  "$@"
