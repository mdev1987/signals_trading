#!/usr/bin/env bash
# Start the v8 paper lane without oxmgr or uv.
#
#   bash deploy/run_lane.sh                 # panel-friendly one-liner
#   bash deploy/run_lane.sh --no-notify     # extra flags are forwarded
#   RUN_DIR=/path/to/run bash deploy/run_lane.sh
#   PYTHON=/usr/bin/python3.14 bash deploy/run_lane.sh
#
# It runs from the repo root, sets PYTHONPATH=src, uses .venv/bin/python when
# present (otherwise PYTHON, python3 or python), and execs the lane so SIGTERM
# reaches Python directly. Paper only: no --mode live, no --execute.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -n "${PYTHON:-}" ]]; then
  PY="$PYTHON"
elif [[ -x "$ROOT/.venv/bin/python" ]]; then
  PY="$ROOT/.venv/bin/python"
elif command -v python3 >/dev/null 2>&1; then
  PY="$(command -v python3)"
else
  PY="$(command -v python)"
fi

# Keep the sample name stable across restarts. On a host that already has the
# canonical run directory, resume it; otherwise start a clearly separate one.
if [[ -z "${RUN_DIR:-}" ]]; then
  if [[ -d "$ROOT/output/paper/stream_migrate_v8_firstprint05_20261206" ]]; then
    RUN_DIR="$ROOT/output/paper/stream_migrate_v8_firstprint05_20261206"
  else
    RUN_DIR="$ROOT/output/paper/stream_migrate_v8_panel"
  fi
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

# The canonical v8 sample predates the strategy fingerprint. Resuming it is a
# reviewed migration, so this wrapper opts in explicitly instead of making the
# operator remember the flag. New run directories never need it.
LEGACY_FLAG=()
if [[ -f "$RUN_DIR/state.json" ]] && ! grep -q '"strategy"' "$RUN_DIR/state.json"; then
  echo "run_lane: resuming a pre-fingerprint state with --allow-legacy-state" >&2
  LEGACY_FLAG=(--allow-legacy-state)
fi

exec "$PY" "$ROOT/src/stream_migrate_lane.py" \
  --run-dir "$RUN_DIR" \
  --env-file "$ROOT/.env" \
  ${LEGACY_FLAG[@]+"${LEGACY_FLAG[@]}"} \
  --mode paper \
  --min-liquidity-sol 30 --allowed-pools pump-amm \
  --horizon-s 30 --freshness-ms 60000 \
  --entry-window-ms 5000 --entry-deadline-ms 150 \
  --min-notional-sol 0.01 --min-first-print-sol 0.5 \
  --notional-sol 0.1 --fee 0.0125 --max-open 10 \
  --cabalspy-sample 0 --record-min-liquidity-sol 0 \
  --quote-checks --entry-quote-required \
  --quote-slippage-bps 50 --quote-max-slippage-bps 1000 \
  --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
  --notify \
  "$@"
