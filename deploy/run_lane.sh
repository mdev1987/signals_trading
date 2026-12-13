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
  if [[ -d "$ROOT/output/paper/stream_migrate_v8_directentry_20261213" ]]; then
    RUN_DIR="$ROOT/output/paper/stream_migrate_v8_directentry_20261213"
  else
    RUN_DIR="$ROOT/output/paper/stream_migrate_v8_panel"
  fi
fi

export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"

# Legacy-state migration is opt-in. The wrapper only auto-enables it for the
# exact canonical v8 sample directory; any other run directory with a
# pre-fingerprint state.json is refused unless ALLOW_LEGACY_STATE=1 is set
# explicitly for a one-time audited migration. This prevents a user-supplied
# directory from silently bypassing the strategy fingerprint check.
CANONICAL_RUN_DIR="$ROOT/output/paper/stream_migrate_v8_directentry_20261213"
_abs() { ( cd "$1" 2>/dev/null && pwd -P ) || printf '%s\n' "$1"; }
LEGACY_FLAG=()
if [[ -f "$RUN_DIR/state.json" ]] && ! grep -q '"strategy"' "$RUN_DIR/state.json"; then
  if [[ "${ALLOW_LEGACY_STATE:-0}" == "1" ]]; then
    echo "run_lane: ALLOW_LEGACY_STATE=1; migrating a pre-fingerprint state" >&2
    LEGACY_FLAG=(--allow-legacy-state)
  elif [[ "$(_abs "$RUN_DIR")" == "$(_abs "$CANONICAL_RUN_DIR")" ]]; then
    echo "run_lane: resuming the canonical v8 sample with --allow-legacy-state" >&2
    LEGACY_FLAG=(--allow-legacy-state)
  else
    echo "run_lane: $RUN_DIR has a pre-fingerprint state.json; refusing to" >&2
    echo "bypass the strategy check automatically. Audit the stored config," >&2
    echo "then rerun with ALLOW_LEGACY_STATE=1 for a one-time migration, or" >&2
    echo "start a new --run-dir." >&2
    exit 2
  fi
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
  --notional-sol 0.5 --fee 0.0125 --max-open 10 \
  --cabalspy-sample 0 --record-min-liquidity-sol 0 \
  --quote-checks --entry-quote-required \
  --quote-slippage-bps 50 --quote-max-slippage-bps 1000 \
  --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
  --entry-impact-fallback --live-reclaim-ata-rent \
  --notify \
  "$@"
