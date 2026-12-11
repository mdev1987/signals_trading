# signals_trading

Research repo for a Solana pump.fun migration strategy, with one paper lane
deployed 24/7 on a VPS.

**Current lane:** `stream-migrate` (v8) — on a WSOL-quoted pump.fun migration
with `quoteInPool >= 30 SOL` and a first BUY print `>= 0.5 SOL`, buy 0.1 SOL
within 150 ms, sell at 30 s. Paper only. Pre-registration:
[`docs/V8_FIRST_PRINT_PREREGISTRATION.md`](docs/V8_FIRST_PRINT_PREREGISTRATION.md).

Everything else in `src/` and `docs/` is the research trail behind that lane
(v1–v7, the channel lane, execution-cost and exit studies). It is kept because
the samples and the reasons for rejection are the evidence; it is not part of
the deployment.

## Status

| | |
|---|---|
| lane | v8, paper, oxmgr app `stream-migrate` |
| sample | 153 closed / 300 checkpoint, +1.15 SOL, PF 5.09, 0 crashes (2026-12-09) |
| live trading | **off** — no key on the host, `LIVE_TRADING_ENABLED=0` |
| next decision | 300 closed (~Dec 11–13), [`docs/V8_CHECKPOINT_300.md`](docs/V8_CHECKPOINT_300.md) |
| live test | pre-registered, not started, [`docs/V8_LIVE_CANARY_PREREGISTRATION.md`](docs/V8_LIVE_CANARY_PREREGISTRATION.md) |

## Run it locally

```bash
uv sync --frozen                 # build .venv from uv.lock
cp .env.example .env             # add JUPITER_API_KEY (paper only needs this)
.venv/bin/python -m pytest src/tests -q
```

No `uv`? The locked dependencies are exported to `deploy/requirements.txt`
(Python >= 3.14, same as `pyproject.toml`):

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r deploy/requirements.txt
```

Paper lane, one process per run directory:

```bash
.venv/bin/python src/stream_migrate_lane.py \
    --run-dir output/paper/stream_migrate_v8_firstprint05_$(date -u +%Y%m%d) \
    --min-liquidity-sol 30 --allowed-pools pump-amm \
    --horizon-s 30 --freshness-ms 60000 --entry-window-ms 5000 \
    --entry-deadline-ms 150 --min-notional-sol 0.01 --min-first-print-sol 0.5 \
    --notional-sol 0.1 --fee 0.0125 --max-open 10 \
    --quote-checks --entry-quote-required --quote-slippage-bps 50 \
    --quote-max-slippage-bps 1000 \
    --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
    --cabalspy-sample 0 --record-min-liquidity-sol 0 --notify
```

Keep the same `--run-dir` across restarts (that is what resumes the sample and
de-duplicates trades); a new name starts a new sample.

On a panel/process manager with a short startup field (Pterodactyl, Botkeep),
use `bash deploy/run_lane.sh` — it sets `PYTHONPATH=src`, picks the interpreter
and passes this exact flag set, so nothing gets truncated.

Daily read, from a run directory (read-only, safe while the lane runs):

```bash
.venv/bin/python src/v8_regime_monitor.py            # newest paper run
.venv/bin/python src/v8_regime_monitor.py --notify   # also send to Telegram
```

## Deploy to a new VPS

One command from this machine (see [`docs/VPS_MIGRATION.md`](docs/VPS_MIGRATION.md)
for the prerequisites and the post-move checks):

```bash
ssh OLD 'cd ~/Programming/signals_trading && oxmgr stop stream-migrate'   # never two on one run dir
scp OLD:/usr/bin/oxmgr /tmp/oxmgr
./deploy/vps.sh migrate NEW_USER@NEW_HOST --oxmgr-bin /tmp/oxmgr --paper \
    --run stream_migrate_v8_firstprint05_20261206
```

`migrate` copies the tracked code, the gitignored secrets and the paper run
directory, then runs `deploy/bootstrap.sh` on the host: uv, oxmgr, `.venv`,
`oxfile.toml` paths, the daemon service and `oxmgr apply`. On an existing host
it is just `./deploy/vps.sh bootstrap HOST` or `./deploy/vps.sh push HOST`.

Routine sync:

```bash
./deploy/vps.sh push HOST --no-secrets   # code only (secrets stay put)
./deploy/vps.sh pull HOST --no-code      # sample back to output/paper/
./deploy/vps.sh pack                     # tarball for a hand-carried move
```

## Layout

| path | what |
|---|---|
| `src/stream_migrate_lane.py` | the deployed lane |
| `src/paper_bot/` | execution adapter (live path included, papers by default), notifier, quotes |
| `src/v8_regime_monitor.py` | daily regime line + falsification tripwires |
| `oxfile.toml` | the oxmgr app definition (the single source of the deployed command) |
| `deploy/` | `vps.sh` (ship/pull/migrate), `bootstrap.sh` (new host) |
| `docs/` | pre-registrations, results, and the research trail |
| `output/` | run directories (gitignored); `output/paper/<run>/` is the sample |

## Rules that matter

- **Paper is the default and never signs.** Live needs `--mode live` **and**
  `--execute` **and** `LIVE_TRADING_ENABLED=1`, and nothing authorises it.
- **Never pool samples.** Each lane version has its own run directory and its
  own line in every report; v1–v8, the archive study and the canary are never
  merged.
- **Never retune a frozen threshold on its own sample.** A different gate, exit
  or size is a new pre-registration and a new run directory.
- **Never point two processes at one run directory.** Both paper and live now
  take `lane.lock`; the second process is refused. The lane also de-duplicates
  by `(mint, entry_ts)`, but two lanes on one signal still double the sample.
- **A run directory belongs to one strategy.** `state.json` records a
  fingerprint of every setting that changes candidate acceptance, quoting,
  entry timing or exit measurement, plus the live signer and execution
  provider. A resume with a different value is refused, and a missing or
  unreadable `state.json` is refused when the directory already has history. A
  pre-fingerprint run needs an audited `--allow-legacy-state`; the deployment
  wrapper only auto-applies it to the exact canonical v8 sample, otherwise it
  requires `ALLOW_LEGACY_STATE=1`.
- **Live safety maths use effective values.** Priority fees and Jito tips are
  resolved from the CLI or the environment once, then used for the fingerprint,
  the balance preflight and the fee-budget check. The RPC endpoint is
  fingerprinted as a digest, and a changed endpoint refuses a resume.
- **A live fill is on-chain or unresolved.** The prepared quote is never a
  fallback for executed amounts. If the response omits either side, the fill is
  rebuilt from the confirmed transaction's balance deltas; if that cannot be
  read, entries stay blocked. Fees, tips and token-account rent are booked
  separately from trade value.
- `.env`, `config.ini`, sessions and `output/` are gitignored and must stay out
  of git.
