#!/usr/bin/env bash
# Sync the project to/from a VPS, or migrate it to a new one.
#
#   ./deploy/vps.sh push   user@host [options]
#   ./deploy/vps.sh pull   user@host [options]
#   ./deploy/vps.sh migrate user@host [options]
#   ./deploy/vps.sh bootstrap user@host [options]
#   ./deploy/vps.sh pack   [options]
#
# Options
#   --remote-dir DIR   destination directory (default: /home/mdev/Programming/signals_trading)
#   --run NAME         paper run directory to copy (default: newest output/paper/stream_migrate_*)
#   --no-secrets       skip .env, config.ini and tg_session.session
#   --no-run           skip the paper run directory
#   --no-code          skip the tracked code (pull/push the sample only)
#   --paper            ship secrets with SOLANA_PRIVATE_KEY and
#                      LIVE_TRADING_ENABLED=0 stripped (push/migrate only)
#   --delete           delete files on the destination that are absent here (code only)
#   --dry-run          show what rsync would do
#   --oxmgr-bin PATH   ship this oxmgr binary to the host and install it
#   --no-apply         bootstrap prerequisites only, do not apply oxfile.toml
#
# What is copied
#   code + docs   every tracked file (git ls-files), never .venv, caches, .git or replay data
#   secrets       .env, config.ini, tg_session.session (gitignored, never committed)
#   sample        one paper run directory, so a migrated lane resumes the same sample
#
# Push overwrites the destination secrets; pull never overwrites the local
# ones (it writes <file>.remote instead), because the local and host copies
# legitimately differ. `migrate` also runs `uv sync`, points oxfile.toml at the
# destination directory and applies it with oxmgr. It never touches a running
# app on the source host.

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DEFAULT_REMOTE_DIR="/home/mdev/Programming/signals_trading"
SECRETS=(.env config.ini tg_session.session)

CMD="${1:-}"
shift || true
HOST="${1:-}"
if [[ -z "$CMD" || ( -z "$HOST" && "$CMD" != "pack" ) ]]; then
  sed -n '2,25p' "$0" | sed 's/^# \{0,1\}//'
  exit 2
fi
[[ -n "$HOST" ]] && shift || true

REMOTE_DIR="$DEFAULT_REMOTE_DIR"
RUN=""
USE_SECRETS=1
USE_RUN=1
USE_CODE=1
PAPER=0
DELETE=0
DRY=0
OXMGR_BIN=""
NO_APPLY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --remote-dir) REMOTE_DIR="$2"; shift 2 ;;
    --run) RUN="$2"; shift 2 ;;
    --no-secrets) USE_SECRETS=0; shift ;;
    --no-run) USE_RUN=0; shift ;;
    --no-code) USE_CODE=0; shift ;;
    --paper) PAPER=1; shift ;;
    --oxmgr-bin) OXMGR_BIN="$2"; shift 2 ;;
    --no-apply) NO_APPLY=1; shift ;;
    --delete) DELETE=1; shift ;;
    --dry-run) DRY=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

RSYNC_OPTS=(-a --human-readable --info=stats1)
[[ $DRY -eq 1 ]] && RSYNC_OPTS+=(--dry-run)

# Never copy build products, caches, agent state or replay data.
EXCLUDES=(
  --exclude=.venv/ --exclude=__pycache__/ --exclude=.pytest_cache/
  --exclude=.ruff_cache/ --exclude=.git/ --exclude=.opencode/
  --exclude=.playwright-mcp/ --exclude=replay/ --exclude='*.jsonl.zst'
)

if [[ -z "$RUN" ]]; then
  if [[ "$CMD" == "pull" ]]; then
    # The sample lives on the remote host, so ask it which run is newest.
    RUN="$(ssh "$HOST" "ls -1dt '$REMOTE_DIR'/output/paper/stream_migrate_* 2>/dev/null | head -1" 2>/dev/null | xargs -r basename || true)"
    RUN="${RUN%.disabled}"
  else
    RUN="$(cd "$REPO_ROOT" && ls -1dt output/paper/stream_migrate_* 2>/dev/null | head -1 || true)"
    RUN="${RUN#output/paper/}"
  fi
fi
[[ -n "$RUN" ]] && echo "==> run: $RUN"

sync_code() {
  local direction="$1"
  if [[ "$direction" == "push" ]]; then
    echo "==> code + docs -> $HOST:$REMOTE_DIR"
    git -C "$REPO_ROOT" ls-files -z \
      | rsync "${RSYNC_OPTS[@]}" "${EXCLUDES[@]}" ${DELETE:+--delete} \
          --from0 --files-from=- "$REPO_ROOT/" "$HOST:$REMOTE_DIR/"
  else
    echo "==> code + docs <- $HOST:$REMOTE_DIR (tracked files only)"
    local list
    list="$(mktemp)"
    git -C "$REPO_ROOT" ls-files > "$list"
    rsync "${RSYNC_OPTS[@]}" --files-from="$list" "$HOST:$REMOTE_DIR/" "$REPO_ROOT/"
    rm -f "$list"
  fi
}

sync_secrets() {
  local direction="$1"
  local present=() f
  if [[ "$direction" == "push" ]]; then
    for f in "${SECRETS[@]}"; do [[ -f "$REPO_ROOT/$f" ]] && present+=("$f"); done
    [[ ${#present[@]} -eq 0 ]] && { echo "==> secrets: none local, skipping"; return; }
    echo "==> secrets -> $HOST: ${present[*]}"
    if [[ $PAPER -eq 1 ]]; then
      # Paper mode never needs a key: ship a copy with the signer and the live
      # opt-in stripped, so a new host cannot trade even by accident.
      local stage
      stage="$(mktemp -d)"
      for f in "${present[@]}"; do cp "$REPO_ROOT/$f" "$stage/$f"; done
      if [[ -f "$stage/.env" ]]; then
        sed -i -E 's/^SOLANA_PRIVATE_KEY=.*/SOLANA_PRIVATE_KEY=/; s/^LIVE_TRADING_ENABLED=.*/LIVE_TRADING_ENABLED=0/' "$stage/.env"
        echo "    paper mode: SOLANA_PRIVATE_KEY and LIVE_TRADING_ENABLED neutralised"
      fi
      rsync "${RSYNC_OPTS[@]}" "${present[@]}" "$stage/" >/dev/null
      for f in "${present[@]}"; do rsync "${RSYNC_OPTS[@]}" "$stage/$f" "$HOST:$REMOTE_DIR/$f"; done
      rm -rf "$stage"
    else
      rsync "${RSYNC_OPTS[@]}" "${present[@]}" "$HOST:$REMOTE_DIR/"
    fi
  else
    # Never overwrite a working local .env with the host's copy: the two can
    # legitimately differ (e.g. the host is paper-only and holds no key).
    echo "==> secrets <- $HOST (saved alongside, local copies untouched)"
    for f in "${SECRETS[@]}"; do
      rsync "${RSYNC_OPTS[@]}" "$HOST:$REMOTE_DIR/$f" "$REPO_ROOT/$f.remote" 2>/dev/null \
        || echo "    $f: not present on host"
    done
  fi
}

sync_run() {
  local direction="$1"
  [[ -z "$RUN" ]] && { echo "==> run: none found, skipping"; return; }
  if [[ "$direction" == "push" ]]; then
    [[ -d "$REPO_ROOT/output/paper/$RUN" ]] || { echo "==> run $RUN not local, skipping"; return; }
    echo "==> paper sample -> $HOST:$REMOTE_DIR/output/paper/$RUN"
    rsync "${RSYNC_OPTS[@]}" "$REPO_ROOT/output/paper/$RUN/" "$HOST:$REMOTE_DIR/output/paper/$RUN/"
  else
    echo "==> paper sample <- $HOST:$REMOTE_DIR/output/paper/$RUN"
    mkdir -p "$REPO_ROOT/output/paper/$RUN"
    rsync "${RSYNC_OPTS[@]}" "$HOST:$REMOTE_DIR/output/paper/$RUN/" "$REPO_ROOT/output/paper/$RUN/" || true
  fi
}

bootstrap() {
  echo "==> bootstrap $HOST:$REMOTE_DIR"
  if [[ -n "$OXMGR_BIN" ]]; then
    echo "==> shipping oxmgr from $OXMGR_BIN"
    rsync "${RSYNC_OPTS[@]}" "$OXMGR_BIN" "$HOST:/tmp/oxmgr.new"
  fi
  local args=(--remote-dir "$REMOTE_DIR")
  [[ $PAPER -eq 1 ]] && args+=(--paper)
  [[ $NO_APPLY -eq 1 ]] && args+=(--no-apply)
  if [[ -n "$OXMGR_BIN" ]]; then
    args+=(--oxmgr-bin /tmp/oxmgr.new)
  fi
  local quoted=""
  local a
  for a in "${args[@]}"; do quoted+=" $(printf '%q' "$a")"; done
  ssh "$HOST" "bash -s --$quoted" < "$REPO_ROOT/deploy/bootstrap.sh"
}

pack() {
  local stamp out
  stamp="$(date -u +%Y%m%d_%H%M)"
  out="$REPO_ROOT/signals_trading_${stamp}.tar.zst"
  echo "==> packing tracked files + secrets${RUN:+ + run $RUN} -> $out"
  {
    git -C "$REPO_ROOT" ls-files
    [[ $USE_SECRETS -eq 1 ]] && for f in "${SECRETS[@]}"; do [[ -f "$REPO_ROOT/$f" ]] && echo "$f"; done
    [[ $USE_RUN -eq 1 && -n "$RUN" && -d "$REPO_ROOT/output/paper/$RUN" ]] && \
      (cd "$REPO_ROOT" && find "output/paper/$RUN" -type f)
  } | tar --zstd -cf "$out" -C "$REPO_ROOT" -T -
  ls -lh "$out"
}

case "$CMD" in
  push)
    if [[ $USE_CODE -eq 1 ]]; then sync_code push; fi
    if [[ $USE_SECRETS -eq 1 ]]; then sync_secrets push; fi
    if [[ $USE_RUN -eq 1 ]]; then sync_run push; fi
    ;;
  pull)
    if [[ $USE_CODE -eq 1 ]]; then sync_code pull; fi
    if [[ $USE_SECRETS -eq 1 ]]; then sync_secrets pull; fi
    if [[ $USE_RUN -eq 1 ]]; then sync_run pull; fi
    ;;
  migrate)
    sync_code push
    if [[ $USE_SECRETS -eq 1 ]]; then sync_secrets push; fi
    if [[ $USE_RUN -eq 1 ]]; then sync_run push; fi
    bootstrap
    ;;
  bootstrap) bootstrap ;;
  pack) pack ;;
  *) echo "unknown command: $CMD" >&2; exit 2 ;;
esac
