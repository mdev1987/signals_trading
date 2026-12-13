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

## Encrypted taker key (live)

Do not keep the base58 key in `.env`. Encrypt it at rest and let the process
decrypt it in memory when live mode boots:

```bash
env PYTHONPATH=src .venv/bin/python src/key_crypto.py encrypt
# -> SOLANA_PRIVATE_KEY_ENC=v1:<salt>:<token>
```

Put that line in `.env`, leave `SOLANA_PRIVATE_KEY` blank, keep
`LIVE_TRADING_ENABLED=0` until you mean it. On live boot the password is asked
for on the terminal; a wrong password fails the envelope's HMAC and live refuses
to start. Crypto: PBKDF2-HMAC-SHA256 (600k) → Fernet (AES-128-CBC + HMAC).

For a supervised service with no terminal (oxmgr/systemd) set
`SOLANA_KEY_PASSWORD`; the interactive prompt is preferred and is refused, not
skipped, when there is no terminal. This protects the key *at rest* — it does
not move it off the host, so pair it with a dedicated hot wallet and host
hardening (`docs/KEY_CUSTODY.md`).

## Operate

```bash
oxmgr list                        # status of every app
oxmgr logs stream-migrate -n 50   # recent lane log (or tail the file below)
oxmgr stop stream-migrate         # SIGTERM: persists state.json, writes summary
oxmgr start stream-migrate        # or: oxmgr apply oxfile.toml
kill -USR1 <pid>                  # pause/resume new entries, keep exits
```

Without oxmgr, run the same command under `nohup`/`setsid` and supervise it
with systemd if you want restart-on-crash. On a panel with a short startup
field (Pterodactyl, Botkeep), use the wrapper instead of pasting the long line:

```bash
bash deploy/run_lane.sh            # RUN_DIR=... PYTHON=... to override
```

The wrapper does the `cd`, `PYTHONPATH=src`, interpreter choice and the full
flag set below.

```bash
cd /home/mdev/Programming/signals_trading
mkdir -p logs
PYTHONPATH=src setsid .venv/bin/python src/stream_migrate_lane.py \
    --run-dir output/paper/stream_migrate_v8_firstprint05_20261211 \
    --starting-sol 10 \
    --min-liquidity-sol 30 --allowed-pools pump-amm \
    --horizon-s 30 --freshness-ms 60000 \
    --entry-window-ms 5000 --entry-deadline-ms 150 \
    --min-notional-sol 0.01 --min-first-print-sol 0.5 \
    --notional-sol 0.1 --fee 0.0125 --max-open 10 \
    --cabalspy-sample 0 --record-min-liquidity-sol 0 \
    --quote-checks --entry-quote-required \
    --quote-slippage-bps 50 --quote-max-slippage-bps 1000 \
    --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
    --notify >> logs/stream-migrate.log 2>&1 &
```

The lane reads `.env` from the current directory (override with
`--env-file`), and `PYTHONPATH=src` is what makes the `paper_bot` imports
resolve. Stop it with `kill -TERM <pid>` (same graceful path as
`oxmgr stop`).

Logs: `~/.local/share/oxmgr/logs/stream-migrate.log`.
Run directory: `output/paper/stream_migrate_v8_firstprint05_20261211/`
(`summary.json`, `trades.jsonl`, `quotes.jsonl`, `filters.jsonl`, `state.json`).

The console is meant to be readable: a startup banner, a `candidate` line when
a migration passes the liquidity/pool/WSOL gate, `skip` lines for the first-print
gate and expired windows, one `entry`/`exit` line per trade with the running
balance and PF, and a `status` block every 5 minutes (`--status-every-s 60` for
one a minute, `0` to turn it off):

```
status    up 2d12h | feed ok (0.3s) | msgs 18402 | migrations 57 (last 4m)
          entries 5 | open 1 | pending 0 | closed 4 | pnl +0.0312 SOL | win 75.0% | PF 3.10 | bal 10.0312
          skips  first_print_too_small 22, liquidity_or_pool 41
```

Exit codes are unchanged: `--log-level DEBUG` adds the per-print detail if you
need it.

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
