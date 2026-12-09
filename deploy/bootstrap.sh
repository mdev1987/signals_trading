#!/usr/bin/env bash
# Turn a fresh Ubuntu/Debian host into a running stream-migrate lane.
#
# Run it ON the new host, from the project directory:
#
#   ./deploy/bootstrap.sh --paper
#
# It installs uv, checks oxmgr, builds .venv from uv.lock, repoints the
# absolute paths in oxfile.toml at this directory, and applies the app.
#
# Options
#   --remote-dir DIR   project directory (default: parent of this script)
#   --oxmgr-bin PATH   install this oxmgr binary (copy it from the old host:
#                      scp old:/usr/bin/oxmgr ./oxmgr)
#   --no-service       do not install the oxmgr systemd service
#   --no-apply         install prerequisites only, do not touch oxmgr apps
#   --paper            strip SOLANA_PRIVATE_KEY and force LIVE_TRADING_ENABLED=0
#   --check            print the plan, change nothing
#
# The lane is paper-only by construction: paper mode never signs or broadcasts,
# and `--paper` makes that true even if the .env it was given had a key in it.

set -euo pipefail

SELF_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || pwd)"
if [[ -n "${BASH_SOURCE[0]:-}" ]]; then
  REMOTE_DIR="$(cd "$SELF_DIR/.." && pwd)"
else
  # Piped over ssh (`bash -s`): there is no script path, so the caller's
  # working directory is the best default. deploy/vps.sh always passes
  # --remote-dir, so this only matters for a hand-run copy.
  REMOTE_DIR="$PWD"
fi
OXMGR_BIN=""
SERVICE=1
APPLY=1
PAPER=0
CHECK=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --remote-dir) REMOTE_DIR="$2"; shift 2 ;;
    --oxmgr-bin) OXMGR_BIN="$2"; shift 2 ;;
    --no-service) SERVICE=0; shift ;;
    --no-apply) APPLY=0; shift ;;
    --paper) PAPER=1; shift ;;
    --check) CHECK=1; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
done

say() { printf '==> %s\n' "$*"; }
run() {
  if [[ $CHECK -eq 1 ]]; then
    printf '    [check] %s\n' "$*"
  else
    "$@"
  fi
}

if [[ ! -d "$REMOTE_DIR" ]]; then
  echo "project directory not found: $REMOTE_DIR" >&2
  exit 2
fi
cd "$REMOTE_DIR"
say "project directory: $REMOTE_DIR"

for needed in oxfile.toml uv.lock pyproject.toml; do
  [[ -f "$needed" ]] || { echo "missing $needed in $REMOTE_DIR" >&2; exit 2; }
done

if [[ ! -f .env ]]; then
  say "no .env — copying .env.example"
  run cp .env.example .env
fi

# --- 1. system dependencies -------------------------------------------------
say "checking system dependencies"
missing=()
for tool in python3 git curl; do
  command -v "$tool" >/dev/null 2>&1 || missing+=("$tool")
done
if [[ ${#missing[@]} -gt 0 ]]; then
  say "installing: ${missing[*]}"
  run sudo apt-get update -qq
  run sudo apt-get install -y -qq "${missing[@]}"
fi

python3 -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)' || {
  echo "python3 >= 3.11 is required" >&2
  exit 2
}

# --- 2. uv ------------------------------------------------------------------
if command -v uv >/dev/null 2>&1; then
  say "uv: $(uv --version)"
else
  say "installing uv"
  if [[ $CHECK -eq 1 ]]; then
    printf '    [check] curl -LsSf https://astral.sh/uv/install.sh | sh\n'
  else
    curl -LsSf https://astral.sh/uv/install.sh | sh
    export PATH="$HOME/.local/bin:$PATH"
  fi
fi

# --- 3. oxmgr ---------------------------------------------------------------
if command -v oxmgr >/dev/null 2>&1; then
  say "oxmgr: $(oxmgr --version)"
elif [[ -n "$OXMGR_BIN" && -f "$OXMGR_BIN" ]]; then
  say "installing oxmgr from $OXMGR_BIN"
  target="/usr/local/bin/oxmgr"
  if [[ -w "$(dirname "$target")" ]]; then
    run install -m 755 "$OXMGR_BIN" "$target"
  else
    run sudo install -m 755 "$OXMGR_BIN" "$target"
  fi
else
  if [[ $CHECK -eq 1 ]]; then
    say "oxmgr: missing (a real run needs --oxmgr-bin)"
  else
    cat >&2 <<'MSG'
oxmgr is missing and no --oxmgr-bin was given.

oxmgr is a single static binary. Copy it from the old host:

    scp old-host:/usr/bin/oxmgr ./oxmgr
    ./deploy/bootstrap.sh --oxmgr-bin ./oxmgr

MSG
    exit 2
  fi
fi

# --- 4. python environment --------------------------------------------------
say "building .venv from uv.lock"
run uv sync --frozen

# --- 5. neutralise live credentials if asked --------------------------------
if [[ $PAPER -eq 1 && -f .env ]]; then
  say "paper mode: stripping the signer and the live opt-in from .env"
  if [[ $CHECK -eq 1 ]]; then
    printf '    [check] sed -i SOLANA_PRIVATE_KEY= / LIVE_TRADING_ENABLED=0 .env\n'
  else
    sed -i -E \
      's/^[[:space:]]*(export[[:space:]]+)?SOLANA_PRIVATE_KEY[[:space:]]*=.*/SOLANA_PRIVATE_KEY=/; s/^[[:space:]]*(export[[:space:]]+)?LIVE_TRADING_ENABLED[[:space:]]*=.*/LIVE_TRADING_ENABLED=0/' \
      .env
    # Fail closed: never leave the box with a signer or a live opt-in.
    if grep -Eq '^[[:space:]]*(export[[:space:]]+)?SOLANA_PRIVATE_KEY[[:space:]]*=[[:space:]]*[^[:space:]]' .env \
       || grep -Eq '^[[:space:]]*(export[[:space:]]+)?LIVE_TRADING_ENABLED[[:space:]]*=[[:space:]]*1[[:space:]]*$' .env; then
      echo "refusing to continue: .env still has a signer or a live opt-in" >&2
      exit 1
    fi
  fi
fi

# --- 6. repoint the app definition ------------------------------------------
old_cwd="$(grep -m1 '^cwd = ' oxfile.toml | sed 's/^cwd = "//; s/"$//')"
if [[ -n "$old_cwd" && "$old_cwd" != "$REMOTE_DIR" ]]; then
  say "repointing oxfile.toml: $old_cwd -> $REMOTE_DIR"
  if [[ $CHECK -eq 1 ]]; then
    printf '    [check] sed -i s#%s#%s#g oxfile.toml\n' "$old_cwd" "$REMOTE_DIR"
  else
    sed -i "s#$old_cwd#$REMOTE_DIR#g" oxfile.toml
  fi
else
  say "oxfile.toml already points at $REMOTE_DIR"
fi

# --- 7. daemon as a system service ------------------------------------------
if [[ $SERVICE -eq 1 ]]; then
  if [[ $CHECK -eq 1 ]]; then
    printf '    [check] oxmgr service install (needs root; skipped if unavailable)\n'
  elif oxmgr service status 2>/dev/null | grep -q "active"; then
    say "oxmgr daemon service already active"
  elif sudo -n true 2>/dev/null; then
    say "installing the oxmgr daemon service (survives reboot)"
    sudo oxmgr service install || say "service install failed; the daemon still runs for this session"
  else
    say "WARNING: no passwordless sudo, so the oxmgr daemon will not restart after a reboot"
    say "         fix later with: sudo oxmgr service install"
  fi
fi

# --- 8. apply ---------------------------------------------------------------
if [[ $APPLY -eq 1 ]]; then
  say "validating oxfile.toml"
  run oxmgr validate oxfile.toml
  say "applying oxfile.toml"
  run oxmgr apply oxfile.toml
  if [[ $CHECK -eq 0 ]]; then
    sleep 8
    oxmgr list || true
    echo
    tail -n 5 "$HOME/.local/share/oxmgr/logs/stream-migrate.log" 2>/dev/null || true
    echo
    if [[ -x .venv/bin/python ]]; then
      .venv/bin/python src/v8_regime_monitor.py 2>/dev/null | head -6 || true
    fi
  fi
else
  say "skipping oxmgr apply (--no-apply)"
fi

say "done"
