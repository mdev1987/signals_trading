# Deploying the lane

The deployed thing is one oxmgr app, `stream-migrate`, defined in
[`oxfile.toml`](oxfile.toml). It runs the v8 paper strategy: paper mode,
quote-only, never signs or broadcasts.

If you are moving to a new host, read
[`docs/VPS_MIGRATION.md`](docs/VPS_MIGRATION.md) first and use
`./deploy/vps.sh migrate`. This page is the short operational reference for a
host that already has the project.

## What a host needs

| requirement | why |
|---|---|
| Ubuntu/Debian, `python3 >= 3.11`, `git`, `curl` | bootstrap installs these if missing |
| `uv` | builds `.venv` from `uv.lock` (bootstrap installs it) |
| `oxmgr` | the process supervisor; a single static binary (bootstrap installs it) |
| clock synced | the lane timestamps with the host clock: `timedatectl set-ntp true` |
| ~2 GB free disk | logs and run directories |
| outbound HTTPS | pumpapi stream (WSS), Jupiter quotes, Telegram |

## First start on a host

```bash
# from a synced project directory, on the host
./deploy/bootstrap.sh --paper
```

It installs uv/oxmgr if needed, runs `uv sync --frozen`, points `oxfile.toml`
at this directory, installs the oxmgr daemon service (so the lane survives a
reboot) and applies the app. `--paper` empties `SOLANA_PRIVATE_KEY` and sets
`LIVE_TRADING_ENABLED=0`, so an unattended restart cannot trade.

Without root, `oxmgr service install` is skipped and the daemon will not come
back after a reboot; the script says so. Fix with `sudo oxmgr service install`.

## Configuration

Secrets live in `.env` (gitignored, copied from `.env.example`):

| variable | paper | live |
|---|---|---|
| `JUPITER_API_KEY` | **yes** | yes |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | optional (start/stop/open/close + daily line) | optional |
| `HELIUS_API_KEY` | optional (metadata on each migration) | optional |
| `SOLANA_PRIVATE_KEY`, `SOLANA_RPC_URL` | **must stay empty** | required |
| `LIVE_TRADING_ENABLED=1` | **must stay 0** | required |

Live also needs `--mode live --execute` in the app command. It is not enabled
anywhere, and the only pre-registered path to it is
[`docs/V8_LIVE_CANARY_PREREGISTRATION.md`](docs/V8_LIVE_CANARY_PREREGISTRATION.md).

## Operate

```bash
oxmgr list                        # status of every app
oxmgr logs stream-migrate -n 50   # recent lane log (or tail the file below)
oxmgr stop stream-migrate         # SIGTERM: persists state.json, writes summary
oxmgr start stream-migrate        # or: oxmgr apply oxfile.toml
kill -USR1 <pid>                  # pause/resume new entries, keep exits
```

Logs: `~/.local/share/oxmgr/logs/stream-migrate.log`.
Run directory: `output/paper/stream_migrate_v8_firstprint05_20261206/`
(`summary.json`, `trades.jsonl`, `quotes.jsonl`, `filters.jsonl`, `state.json`).

The run directory is the sample. It resumes from `state.json` and de-duplicates
trades by `(mint, entry_ts)`; **never point two processes at one run
directory**, and do not edit anything in it.

## Check it

```bash
.venv/bin/python src/v8_regime_monitor.py           # the daily regime line
.venv/bin/python src/v8_regime_monitor.py --notify  # + Telegram
```

A non-zero exit means a **HARD** tripwire fired: crash rate above 2.5 % at 300
closed trades, or PF below 1.0 at 1,000. In that case stop the lane, leave the
sample untouched and add a `NOTE.md` beside it — the rule is in
[`docs/V8_CHECKPOINT_300.md`](docs/V8_CHECKPOINT_300.md).

Daily line on a schedule (user crontab, no root):

```cron
10 0 * * * cd $HOME/Programming/signals_trading && \
  .venv/bin/python src/v8_regime_monitor.py --notify \
  >> $HOME/.local/share/oxmgr/logs/regime.log 2>&1
```

## Common failures

| symptom | cause / fix |
|---|---|
| `closed 0` after a move | run directory did not arrive, or `oxfile.toml` points at a different one — stop and fix the path |
| entries stop, log keeps filtering | the gate is rejecting: check `gate rejects` in the monitor. Do **not** lower the cut mid-sample |
| `non_wsol_quote` rising | mints quoting in another mint; expected, the lane skips them |
| no Telegram messages | `TELEGRAM_*` missing from `.env`, or the bot was removed from the chat |
| lane gone after reboot | the oxmgr daemon was not installed as a service: `sudo oxmgr service install` |
| `flock`/lock error at start | another process is on the same run directory |

## What not to change

The size, gate, horizon, exit, guards and fee are the pre-registered contract.
Changing any of them makes a new version with its own run directory and its own
pre-registration — never a tweak to the running sample.
