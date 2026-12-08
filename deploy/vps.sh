#!/usr/bin/env bash
# Sync the project to/from a VPS, or migrate it to a new one.
#
#   ./deploy/vps.sh push   user@host [options]
#   ./deploy/vps.sh pull   user@host [options]
#   ./deploy/vps.sh migrate user@host [options]
#   ./deploy/vps.sh pack   [options]
#
# Options
#   --remote-dir DIR   destination directory (default: /home/mdev/Programming/signals_trading)
#   --run NAME         paper run directory to copy (default: newest output/paper/stream_migrate_*)
#   --no-secrets       skip .env, config.ini and tg_session.session
#   --no-run           skip the paper run directory
#   --delete           delete files on the destination that are absent here (code only)
#   --dry-run          show what rsync would do
#
# What is copied
#   code + docs   every tracked file (git ls-files), never .venv, caches, .git or replay data
#   secrets       .env, config.ini, tg_session.session (gitignored, never committed)
#   sample        one paper run directory, so a migrated lane resumes the same sample
#
# `migrate` also runs `uv sync`, points oxfile.toml at the destination directory
# and applies it with oxmgr. It never touches a running app on the source host.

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
DELETE=0
DRY=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --remote-dir) REMOTE_DIR="$2"; shift 2 ;;
    --run) RUN="$2"; shift 2 ;;
    --no-secrets) USE_SECRETS=0; shift ;;
    --no-run) USE_RUN=0; shift ;;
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
  RUN="$(cd "$REPO_ROOT" && ls -1dt output/paper/stream_migrate_* 2>/dev/null | head -1 || true)"
  RUN="${RUN#output/paper/}"
fi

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
  local present=()
  for f in "${SECRETS[@]}"; do
    if [[ "$direction" == "push" && -f "$REPO_ROOT/$f" ]]; then present+=("$f"); fi
    if [[ "$direction" == "pull" ]]; then present+=("$f"); fi
  done
  [[ ${#present[@]} -eq 0 ]] && { echo "==> secrets: none to copy"; return; }
  echo "==> secrets ($direction): ${present[*]}"
  if [[ "$direction" == "push" ]]; then
    rsync "${RSYNC_OPTS[@]}" "${present[@]}" "$HOST:$REMOTE_DIR/"
  else
    rsync "${RSYNC_OPTS[@]}" "$HOST:$REMOTE_DIR/${present[@]}" "$REPO_ROOT/" || true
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
  ssh "$HOST" 'bash -s' <<EOF
set -euo pipefail
cd "$REMOTE_DIR"
command -v uv    >/dev/null || { echo "uv is missing: curl -LsSf https://astral.sh/uv/install.sh | sh"; exit 1; }
command -v oxmgr >/dev/null || { echo "oxmgr is missing (see docs/VPS_MIGRATION.md)"; exit 1; }
uv sync --frozen
old="\$(grep -m1 '^cwd = ' oxfile.toml | sed 's/^cwd = "//; s/"\$//')"
if [ -n "\$old" ] && [ "\$old" != "$REMOTE_DIR" ]; then
  echo "==> repointing oxfile.toml: \$old -> $REMOTE_DIR"
  sed -i "s#\$old#$REMOTE_DIR#g" oxfile.toml
fi
oxmgr apply oxfile.toml
sleep 8
oxmgr list | grep stream-migrate || true
tail -n 3 "\$HOME/.local/share/oxmgr/logs/stream-migrate.log" 2>/dev/null || true
EOF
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
    sync_code push; [[ $USE_SECRETS -eq 1 ]] && sync_secrets push; [[ $USE_RUN -eq 1 ]] && sync_run push
    ;;
  pull)
    sync_code pull; [[ $USE_SECRETS -eq 1 ]] && sync_secrets pull; [[ $USE_RUN -eq 1 ]] && sync_run pull
    ;;
  migrate)
    sync_code push; [[ $USE_SECRETS -eq 1 ]] && sync_secrets push; [[ $USE_RUN -eq 1 ]] && sync_run push
    bootstrap
    ;;
  pack) pack ;;
  *) echo "unknown command: $CMD" >&2; exit 2 ;;
esac
