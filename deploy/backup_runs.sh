#!/usr/bin/env bash
# Nightly tarball of the run directories — the project's only forward evidence.
#
#   BACKUP_DIR        destination (default $HOME/backups/signals_trading)
#   BACKUP_KEEP       tarballs to retain (default 14)
#   BACKUP_SSH_TARGET optional rsync destination, e.g. user@host:/backups/sig
#   RUNS_DIR          source tree (default <repo>/output)
#
# What is inside: `output/` only — paper and live run directories, their
# trades/quotes/filters/state and the lane logs. What is deliberately outside:
# `.env`, key material, `.venv`, the repository itself. A tarball that can leak
# the private key is a worse problem than a lost sample, and the repository is
# already on the remote.
#
# The tarball is written 0600 and only replaces the previous file after the
# archive has been listed successfully, so a failed run never leaves a
# truncated backup behind.
#
# Same-disk backups survive an accidental `rm`, a bad deploy or a bad analysis
# script; they do not survive disk or VM loss. Set BACKUP_SSH_TARGET (or pull
# the tarball with scp) for the off-host copy — see docs/BACKUPS.md.
#
# Usage:
#   deploy/backup_runs.sh                 # create, verify, prune
#   deploy/backup_runs.sh --list          # list local backups
#   deploy/backup_runs.sh --verify FILE   # list a tarball's contents
#   deploy/backup_runs.sh --dry-run       # show what would be written

set -euo pipefail

umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

SRC="${RUNS_DIR:-$ROOT/output}"
DEST="${BACKUP_DIR:-$HOME/backups/signals_trading}"
KEEP="${BACKUP_KEEP:-14}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
ARCHIVE="$DEST/runs-$STAMP.tar.gz"

list_backups() {
    find "$DEST" -maxdepth 1 -type f -name 'runs-*.tar.gz' -printf '%T@ %s %p\n' \
        2>/dev/null | sort -rn | while read -r _ _ path; do
            printf '%s\n' "$path"
        done
}

verify_archive() {
    local archive="$1"
    tar -tzf "$archive" > /dev/null
}

case "${1:-}" in
    --list)
        list_backups
        exit 0
        ;;
    --verify)
        [ $# -ge 2 ] || { echo "usage: $0 --verify FILE" >&2; exit 2; }
        verify_archive "$2"
        tar -tzf "$2" | sed -n '1,5p'
        printf 'ok: %s entries\n' "$(tar -tzf "$2" | wc -l)"
        exit 0
        ;;
esac

[ -d "$SRC" ] || { echo "no run directory: $SRC" >&2; exit 1; }
if [ -z "$(find "$SRC" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "refusing to back up an empty $SRC" >&2
    exit 1
fi
mkdir -p "$DEST"

if [ "${1:-}" = "--dry-run" ]; then
    echo "would archive $SRC -> $ARCHIVE ($(du -sh "$SRC" | cut -f1))"
    exit 0
fi

TMP="$DEST/.runs-$STAMP.tar.gz.partial"
SRC_PARENT="$(dirname "$SRC")"
SRC_NAME="$(basename "$SRC")"
trap 'rm -f "$TMP"' EXIT
tar -czf "$TMP" -C "$SRC_PARENT" "$SRC_NAME"
verify_archive "$TMP"
mv -f "$TMP" "$ARCHIVE"
trap - EXIT

SIZE="$(du -h "$ARCHIVE" | cut -f1)"
printf 'backup %s (%s) from %s\n' "$ARCHIVE" "$SIZE" "$SRC"

if [ -n "${BACKUP_SSH_TARGET:-}" ]; then
    rsync -a --partial "$ARCHIVE" "$BACKUP_SSH_TARGET/"
    printf 'copied to %s\n' "$BACKUP_SSH_TARGET"
fi

mapfile -t ALL < <(list_backups)
if [ "${#ALL[@]}" -gt "$KEEP" ]; then
    for old in "${ALL[@]:$KEEP}"; do
        rm -f "$old"
        printf 'pruned %s\n' "$old"
    done
fi

printf 'retained %s of %s\n' "$(list_backups | wc -l)" "$KEEP"
