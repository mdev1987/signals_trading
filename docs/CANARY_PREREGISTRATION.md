# v4 live canary — pre-registration (not active)

Status: **pre-registered 2026-12-04, not active, never started.** This document
fixes the rules before the first live trade. Once a live trade exists, none of
the numbers below may be edited; a change is a new pre-registration and a new
run directory.

**Activation is on hold.** A forward paper validation of the identical v4
config (2026-12-03 23:36 → 2026-12-04 06:56 UTC) failed: 86 trades,
−0.5040 SOL, PF 0.561, `tail40` 9.3 %. The execution adapter is still valid,
but the canary is an execution test of an edge that has not reproduced
forward. Do not activate until a new decision addresses that.

The canary tests the **execution path**, not the edge. The edge decision is
already made: paper v4 passed its 300-trade checkpoint
(`tail40` 5.0 %, +2.0565 SOL, PF 1.92) and is frozen. The canary is never
pooled with paper v4, v1, v2, v3, TP50, V2, Stage A or
`pumpfun_jupiter_compound_v1`.

## 1. Scope

| item | value |
|---|---|
| rule | `scanner_pumpfun_amm_migrate_liquidity_v1` |
| signal | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL` |
| entry window | 5 s, freshness 60 s |
| horizon | 30 s |
| guards | `--max-entry-price-impact-pct 25`, `--max-entry-price-gap 3` |
| entry mode | `prepare → guard → execute` |
| exit | exact raw `entry_out_amount` at the horizon |
| paper fee overlay | **not applied**; live PnL is executed SOL net of fees |
| sample window | 50 closed live trades or 7 days, whichever comes first |

The signal, gate, guards, sizing and hold are unchanged from the frozen v4
pre-registration. The only change is live execution.

## 2. Size and risk caps

| cap | value |
|---|---|
| notional per trade | **0.02 SOL** |
| `max_open` | **3** |
| maximum deployed exposure | **0.06 SOL** |
| dedicated wallet funding | **0.5 SOL** (gas + one stuck exit buffer) |
| minimum wallet reserve | **0.05 SOL** |
| daily realised loss cap | **0.05 SOL** |
| slippage | 50 bps, widening ladder capped at 100 bps |
| wallet drift alert / entry block | 0.05 SOL |
| wallet reconcile interval | 300 s |
| close on `SIGTERM` | on, 30 s deadline |

No threshold, size, horizon or guard may change during the canary. A loss at
the daily cap stops **new entries** for the rest of the UTC day; open positions
still exit normally. A wallet/state mismatch or an unresolved broadcast stops
new entries until an operator reconciles the wallet.

## 3. Activation gates (all required)

The canary does not start until every box is true. This section is the
operator's checklist, not a description of the current state.

- [ ] This document is committed on `main` **before** the first live trade.
- [ ] A dedicated canary wallet is created; it holds exactly the 0.5 SOL
      funding and nothing else.
- [ ] `SOLANA_PRIVATE_KEY` and `SOLANA_RPC_URL` are added to the VPS `.env`
      (never committed). The key is never printed in logs or reports.
- [ ] `LIVE_TRADING_ENABLED=1` is set in the VPS `.env` for the canary app only.
- [ ] A separate `oxfile`/app and run directory exist:
      `output/live/stream_migrate_v4_hold30_canary`.
- [ ] `--mode live --execute` is in the app command; paper app 41 stays
      stopped.
- [ ] One named operator is watching the first session and can run the kill
      switch.
- [ ] A fresh `state.json` (no paper mode tag) and an empty
      `intents.jsonl` are in the live run directory.
- [ ] A paper smoke of the exact command (with `--mode paper`) passes on the
      host in the same session.
- [ ] The first live trade is placed manually by the operator, not by an
      unattended restart.
- [ ] The kill switch is tested: stop the app, confirm no forced sale, confirm
      `state.json` and `intents.jsonl` are consistent.

If any box is false, the canary is **not active** and live stays off.

## 4. Exact command (not run)

```bash
env PYTHONPATH=src .venv/bin/python src/stream_migrate_lane.py \
  --mode live --execute \
  --run-dir output/live/stream_migrate_v4_hold30_canary \
  --min-liquidity-sol 30 --horizon-s 30 \
  --freshness-ms 60000 --entry-window-ms 5000 \
  --notional-sol 0.02 --min-notional-sol 0.01 \
  --max-open 3 \
  --max-entry-price-impact-pct 25 --max-entry-price-gap 3 \
  --live-max-notional-sol 0.02 \
  --live-min-sol-reserve 0.05 \
  --live-max-daily-loss-sol 0.05 \
  --live-slippage-bps 50 --live-max-slippage-bps 100 \
  --live-wallet-drift-sol 0.05 \
  --live-reconcile-interval-s 300 \
  --live-close-on-stop --live-stop-close-s 30 \
  --no-record-filters --notify
```

`--record-filters` stays off: the canary is an execution test and CabalSpy
credits are not part of it. Notifications stay on so the operator sees every
open/close and any wallet mismatch.

## 5. Primary endpoints

Measured over the 50-trade / 7-day window, on executed amounts only:

1. **Confirmation rate** — buy and sell each ≥ 95 %.
2. **Executed PnL and profit factor after all fees**.
3. **`tail40`** on executed fills.
4. **Order → confirmation latency** p50 / p90, separated into quote, sign and
   broadcast.
5. **Unknown / unreconciled states** — target zero, any count is reported.
6. **Fee accounting completeness** — share of trades with `fees_known=true`.
7. **Wallet-vs-ledger drift** — absolute maximum and any alert.

## 6. Pass, fail and stop rules

**Continue past the canary only if all of:**

- buy and sell confirmation ≥ 95 %;
- zero unexplained unknown states, zero double-spends;
- executed PnL > 0, PF ≥ 1.20;
- `tail40` ≤ 17 % (the v4 paper value plus a 12-point execution allowance);
- drawdown inside the 0.05 SOL daily cap;
- wallet drift never exceeded the 0.05 SOL block without an explanation.

**Stop the canary immediately on any of:**

- a double-spend or a position that cannot be sold;
- a wallet/state mismatch;
- the daily realised-loss cap;
- an unresolved broadcast that an operator cannot reconcile;
- more than 5 % of entries failing to confirm.

Stopping means: disable `LIVE_TRADING_ENABLED`, stop the app, reconcile the
wallet, preserve the run directory, and do not restart until the cause is
written up. Never pool the canary with any paper sample.

## 7. What this canary does not decide

The canary does not re-test the edge, does not justify a larger size, and does
not authorise scaling. A pass only says the execution path behaved within the
pre-registered tolerances on a 0.02 SOL notional. Scaling is a separate
decision with its own pre-registration.

## 8. Current status at commit

- Paper v4 is frozen at 306 trades / +2.0771 SOL; paper app 42 is stopped.
- The forward paper validation of the same config **failed** (86 trades,
  −0.5040 SOL, PF 0.561) and is preserved with a `NOTE.md`; it is never pooled
  with the frozen 300.
- The live adapter is implemented and tested; paper is the default.
- The VPS `.env` has **no** `LIVE_TRADING_ENABLED=1` and **no**
  `SOLANA_PRIVATE_KEY`.
- No live wallet is funded, no live app exists, and no live trade has been
  signed or broadcast.
- Therefore the canary is **pre-registered but not active, and on hold**.
