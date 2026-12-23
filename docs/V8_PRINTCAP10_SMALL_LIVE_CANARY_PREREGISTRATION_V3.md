# v8-printcap10 small live canary (0.04 SOL) — pre-registration v3

Status: **pre-registered 2026-12-24 UTC, before the first fill in the new run
directory.** This v3 supersedes
[`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V2.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V2.md)
(v2, zero fills, one failed entry) and
[`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION.md)
(v1, zero fills, one failed entry). Both earlier small run directories remain
on record with their failure journals and are never reused or pooled. This
document also does **not** amend, re-tune or pool either earlier canary:

- [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md)
  (`canary-v8`, frozen after four closed live trades);
- [`V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md)
  (0.1 SOL `canary-v8-printcap10`, zero fills, stopped).

Operator requested a smaller `0.04 SOL` live smoke canary to validate the live
execution path before starting at `0.1 SOL`. It is never pooled with paper
v8-printcap10 (`stream_migrate_v8_printcap10_20261218`), `canary01`,
`canary02`, the v1/v2 small runs, v8-nocap, v8-directentry, the v4 canary, the
archive study or any other sample.

## 1. Why a v3 amendment before any fill

The v2 small canary ran at `0.04 SOL` with a `500..1000 bps` slippage ladder in
`output/live/stream_migrate_v8_printcap10_canary02_small_v2` on 2026-12-23. It
was stopped after one signed and broadcast entry attempt with **zero closed
trades, zero open positions and zero fills**:

- candidate `AuHgtxbdBQFxpShfGBqq6JN9MsaAmEWTeHMKqr9ppump` produced one
  prepared/broadcast/failed intent sequence; the prepared quote recorded
  `slippage_bps=500`, `in_amount=40000000`, `out_amount=110602767479`,
  `price_sol=3.6165e-07`;
- the transaction landed on Jupiter/Dflow program `DF1ow4tsp…` and invoked the
  Pump.fun bonding-curve program `6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P`
  instruction `BuyV3`, which failed with
  `AnchorError ... BondingCurveComplete. Error Number: 6005` (the bonding
  curve had completed and liquidity had already migrated to pump-amm);
- `/execute` reported `status=Failed code=4615026 error=An error occurred: 6005
  (6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P)`. The failed signature was
  journaled as `live_swap_failed` and counted under that real reason;
- because the reverted instruction ran before any swap transfer, no token or
  SOL swap value moved; the wallet fee was `0.000007 SOL`, ending at
  `0.334274509 SOL`;
- a direct `/order` probe for the same mint after the failure returned a
  `Pump.fun Amm` route (`ammKey AxV73qk…`) on the Metis router, confirming the
  fresh pool was quotable once Jupiter's venue selection stopped using the
  completed bonding curve.

The v1 small (`100..200 bps`) and 0.1 SOL `canary02` (`50..100 bps`) attempts
failed on `Slippage tolerance exceeded` at a pump-amm `BuyV2` before any fill;
the broader `500..1000 bps` ladder addressed that price-movement failure. The
v2 failure is different: the quote selected a venue that could no longer
execute at all (`BondingCurveComplete`), so widening slippage cannot fix it.

The v3 amendment adds **live route policy** in the execution path while keeping
the v2 size, slippage ladder and every inherited strategy rule unchanged:

- live `/order` requests force the Metis router
  (`excludeRouters=dflow,okx,jupiterz`) because `excludeDexes` is honoured only
  by Metis;
- those requests exclude the completed Pump.fun bonding curve with
  `excludeDexes=Pump.fun` (exact case-sensitive label; the migrated venue is
  `Pump.fun Amm`);
- before signing or broadcasting, every `routePlan` hop is validated to be
  `Pump.fun Amm`. A missing plan fails closed (`live_route_missing`), a route
  through the completed bonding curve fails as `live_route_not_migrated`, and
  any other venue fails as `live_route_rejected`;
- the live entry window retries `live_route_not_migrated` and `quote_no_route`
  (alongside `quote_not_ready`) within the existing 8-attempt
  `entry_quote_not_ready_retries` budget. Exhausting the retries counts the
  real reason (`live_route_not_migrated`/`quote_no_route`) instead of folding
  it into `entry_quote_unavailable`;
- `prepared` intent rows now journal `router` and `route_plan` (in addition to
  `slippage_bps`) so the exact venue is visible before broadcast; the run
  fingerprint records `live_exclude_routers`, `live_exclude_dexes` and
  `live_allowed_route_labels`.

The `0.04 SOL` size and `500..1000 bps` entry/exit ladder (`5%` base, `10%`
max) are unchanged from v2. The inherited live guards remain in force:

- live fills are still booked from the confirmed on-chain executed amounts,
  fees and rent, not from the quote;
- the live entry premium cap still rejects a buy quote priced more than
  `+50%` over the signal print before signing;
- the symmetric `3×` price-gap guard remains;
- the `-40%` fresh-mark stop-loss still latches and retries the exact raw
  amount sale.

This is a live execution reliability amendment, not an edge claim. Everything
else inherits `canary-v8-printcap10` unchanged.

### Frozen deltas from earlier small presets and from `canary-v8-printcap10`

| field | `canary-v8-printcap10` | v1 small (superseded) | v2 small (superseded) | v3 `canary-v8-printcap10-small` |
|---|---|---|---|---|
| `notional_sol` | `0.1` | `0.04` | `0.04` | `0.04` |
| `live_max_notional_sol` | `0.1` | `0.04` | `0.04` | `0.04` |
| `quote_slippage_bps` | `50` | `100` | `500` | `500` |
| `quote_max_slippage_bps` | `100` | `200` | `1000` | `1000` |
| `live_slippage_bps` | `50` | `100` | `500` | `500` |
| `live_max_slippage_bps` | `100` | `200` | `1000` | `1000` |
| live router filter | none | none | none | `dflow,okx,jupiterz` excluded (Metis only) |
| live venue filter | none | none | none | exclude `Pump.fun`, allow only `Pump.fun Amm` |

Everything else is inherited: `mode=live`, `url` PumpAPI stream,
`min_liquidity_sol=30.0`, `allowed_pools={"pump-amm"}`, `horizon_s=30`,
`tick_ms=250`, `freshness_ms=60000`, `entry_window_ms=5000`,
`entry_deadline_ms=150`, `min_notional_sol=0.01`, `min_first_print_sol=0.5`,
`max_first_print_sol=10.0`, `starting_sol=0.4`, `fee=0.0125`, `max_open=1`,
`quote_checks=true`, `entry_quote_required=true`, `quote_timeout_s=8.0`,
`max_entry_price_impact_pct=25.0`, `max_entry_price_gap=3.0`,
`entry_impact_fallback=false`, `entry_impact_source="price"`,
`entry_quote_not_ready_retries=8`, `live_min_sol_reserve=0.05`,
`live_max_daily_loss_sol=0.15`, `live_close_retry_s=5.0`,
`live_close_on_stop=true`, `live_stop_close_s=30.0`,
`live_reclaim_ata_rent=true`, `live_wallet_drift_sol=0.05`,
`live_reconcile_interval_s=300.0`, `live_max_fee_sol=0.0025`,
`live_stop_loss_pct=0.40`, `live_max_entry_premium_pct=0.50`.

The full source of truth is `CANARY_V8_PRINTCAP10_SMALL` in
`signals_trading_v8_printcap10_standalone/src/stream_lane/constants.py`; tests
pin the complete `canary-v8` fingerprint, the `canary-v8-printcap10` deltas,
the `canary-v8-printcap10-small` v3 deltas and the live route policy.

## 2. Frozen rule

| item | value |
|---|---|
| preset | `--preset canary-v8-printcap10-small` |
| app | `stream-migrate-canary-printcap10-small` |
| run directory | `/home/mdev/Programming/signals_trading_v8_printcap10_standalone/output/live/stream_migrate_v8_printcap10_canary02_small_v3` |
| superseded run directories (never reused) | `output/live/stream_migrate_v8_printcap10_canary02_small` (v1, zero fills), `output/live/stream_migrate_v8_printcap10_canary02_small_v2` (v2, zero fills) |
| launcher | `oxfile.canary.printcap10.small.toml` via `deploy/run_canary_secret.sh` (`LIVE_TRADING_ENABLED=1` only in that app environment) |
| signal / venue | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL`, `pool == "pump-amm"` |
| entry window / deadline | first qualifying BUY print within 150 ms |
| first-print gate | floor `>= 0.5 SOL`; cap: abandon when the first qualifying print is `>= 10 SOL` (`first_print_too_large`) |
| entry execution | prepare unsigned route → route/venue validation → live guards → sign locally → journal → execute → confirm |
| live route policy | force Metis (`excludeRouters=dflow,okx,jupiterz`), exclude completed bonding curve (`excludeDexes=Pump.fun`), require every `routePlan` hop label `Pump.fun Amm` before signing; retry `live_route_not_migrated`/`quote_no_route`/`quote_not_ready` within the 8-attempt entry-quote budget |
| quote guards | `entry_impact_source=price`, `entry_impact_fallback=false`, symmetric price gap 3×, paper quote ladder 500..1000 bps, impact ceiling 25% pinned but inert under source `price` |
| live entry premium cap | reject a buy quote priced more than **+50%** above the signal print (`entry_quote_premium_cap`), checked before the 3× gap guard |
| exit | exact raw `entry_out_amount` sell at entry + 30 s horizon; fresh mark within 60 s; live retries every 5 s and alerts after 12 attempts |
| live stop-loss | fresh mark `<= entry_px × (1 − 0.40)` before the horizon latches `stop_loss` (`exit_trigger_ts` / `exit_trigger_reason` persisted) and retries the sale until filled or the position is otherwise blocked; a rebound cannot cancel a failed sale |
| stake / concurrency | `0.04 SOL` notional, `max_open=1` |
| live slippage ladder | `500..1000 bps` (`500` then `1000`) for entry and exit Jupiter orders |
| close on stop | on, 30 s shutdown close deadline; unsold positions persist for restart |
| ATA rent reclaim | on after a full exit |
| caps | live max notional `0.04 SOL`, reserve `0.05 SOL`, daily realised loss cap `0.15 SOL`, wallet drift `0.05 SOL`, reconcile every `300 s` |
| fee ceiling | `0.0025 SOL` per trade (priority + Jito tip + network fee) |
| launch fees | priority `2000` lamports, Jito tip `10000` lamports, explicitly supplied by the launcher and frozen in the run fingerprint |
| paper / replay | unchanged: both live controls are off unless explicitly configured in live mode; paper `.env` keeps `LIVE_TRADING_ENABLED=0` |
| sample window | 30 closed live trades or 3 days, whichever comes first |

### Stop-loss and entry-premium semantics

Inherited unchanged from
[`V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md)
§2:

- the `-40%` stop reads fresh feed marks (`now_ms - last_ts <= freshness_ms`),
  triggers inclusively at `last_px <= entry_px × (1 − 0.40)`, persists a latch
  before scheduling the exit, survives rebounds/restarts, and uses the normal
  exact-amount live sell path;
- the `+50%` premium cap rejects a prepared buy quote above
  `1.50 × signal_px` with `entry_quote_premium_cap` before the 3× gap guard,
  is asymmetric, and consumes no signature/broadcast when it rejects;
- both are live-only and ignored by paper/replay.

## 3. Scope and caveats

- This is a new run directory (`..._canary02_small_v3`) and a new fingerprint.
  The v1 and v2 small directories remain with their zero-fill failed entry
  journals and their superseded presets; neither is reused or pooled. Starting
  v3 in an earlier directory is refused by the live fingerprint check; do not
  bypass with `--allow-legacy-state`.
- A passing v3 small canary says only that the live execution path works at
  `0.04 SOL` with `500..1000 bps` slippage, the live route policy and the
  stated guardrails. It does **not** authorise starting `canary02` at 0.1 SOL;
  switching to 0.1 SOL is a separate operator decision after reviewing the
  small sample, and must keep the matching pre-registered 0.1 SOL preset with
  its own new pre-registration and run directory if any rule (including the
  route policy) differs from its stored fingerprint.
- The route policy is an execution safety change: it prevents signing a
  transaction against a venue that has already completed. It does not predict
  returns or change the entry/exit timing. A trade can still fail on-chain
  from price movement within the `500..1000 bps` tolerance; fills are
  accounted from on-chain deltas and the inherited `<0.95` partial-fill rule
  still applies. Any change after this pre-registration, before or after
  fills, is a new pre-registration and a new run directory.
- The paper lane and this canary cannot run together on this host: both would
  use the `pumpapi` websocket and double Jupiter quote load. Keep the paper
  lane stopped while the canary runs, or stop the canary first.

## 4. Activation gates (all required)

- [ ] This document is committed on `main` **before** the first fill in the
      new run directory.
- [ ] The full pytest suite passes on the deployed code, including the live
      route-policy tests (`excludeRouters`/`excludeDexes` request params,
      `Pump.fun Amm` route validation, stale-route rejection and entry-window
      retry) and the updated live fingerprint.
- [ ] A dedicated small hot wallet is funded with enough for notional +
      reserve + fees (about `0.33 SOL` remains on the canary wallet; `0.04`
      notional leaves ample margin). Never use the paper wallet or paper
      `.env`.
- [ ] `SOLANA_RPC_URL` and wallet key are configured in the canary app
      environment; prefer encrypted `SOLANA_PRIVATE_KEY_ENC` with
      `SOLANA_KEY_PASSWORD` from `~/.config/signals_trading/canary.keypass`
      through `deploy/run_canary_secret.sh`.
- [ ] `LIVE_TRADING_ENABLED=1` exists only in the canary app environment
      (`oxfile.canary.printcap10.small.toml`); the paper `.env` keeps
      `LIVE_TRADING_ENABLED=0`.
- [ ] A separate app and run directory exist:
      `stream-migrate-canary-printcap10-small` and
      `output/live/stream_migrate_v8_printcap10_canary02_small_v3`.
- [ ] The paper lane is stopped on this host, and the paper comparator is
      recorded before launch.
- [ ] The operator has explicitly approved the v3 small canary launch, has
      verified the kill switch
      (`oxmgr stop stream-migrate-canary-printcap10-small`), and watches the
      first live trade and signature on-chain.
- [ ] A named operator watches the first session.

If any box is false, the canary is **not active**.

## 5. Endpoints and stop rules

Inherit all primary endpoints and stop rules from
[`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md) §5:
≥95% buy/sell confirmation rates (partial fill `<0.95` counts as failed),
executed PnL > 0 and haircut ≥50% of paper on shared mints, `fees_known=true` on
every closed trade, latency p90 `order → confirmed` ≤500 ms and no single
entry above 1 s, zero unresolved broadcasts/unsellable positions/wallet-state
mismatches. Stop immediately (keep sample unpooled) on any double spend, an
unsellable position after bounded retries, a wallet/state mismatch above
0.05 SOL, any unresolved `unknown` intent, the 0.15 SOL daily realised loss cap
(blocks new entries for the rest of the UTC day; open positions still exit),
or the 15-closed-trade gate (`executed PnL < 0` or haircut `< 50%`).

Additional stop conditions for this v3 pre-registration:

- stop if the canary is ever started with a strategy/fingerprint different
  from the frozen v3 preset (the lane refuses the resume; do not bypass with
  `--allow-legacy-state` on a live canary);
- stop if the run directory is not
  `output/live/stream_migrate_v8_printcap10_canary02_small_v3` or if the v1
  or v2 directories are reused;
- stop if the paper lane is found running simultaneously on this host;
- stop if a prepared live entry or exit is ever journaled without a validated
  `Pump.fun Amm` route, or if an on-chain failure reports a route/venue error
  such as `BondingCurveComplete` (6005) or a non-Metis router;
- stop if a latched stop-loss remains unsold after the bounded retries/alert
  and needs operator reconciliation;
- stop if live entries continue to fail on-chain with `Slippage tolerance
  exceeded` even at `500..1000 bps` (do not edit the preset mid-run; stop and
  write a new pre-registration for any new number).

At 30 closed trades, pass only if the inherited criteria hold; otherwise fail
and do not extend or reinterpret the sample.

## 6. Never pooled

The small v3 canary is its own app, own run directory and own line in every
report. It is never merged with the v1/v2 small runs, `canary01`, `canary02`,
paper v8-printcap10, v8-nocap, directentry, frozen v4 or any archive study. A
passing small canary never authorises live scaling on its own.

## 7. Launch configuration

```bash
# DO NOT run until all activation gates are checked and the operator approves.
oxmgr validate oxfile.canary.printcap10.small.toml
oxmgr apply oxfile.canary.printcap10.small.toml
oxmgr status stream-migrate-canary-printcap10-small
```

`oxfile.canary.printcap10.small.toml` carries the explicit priority fee
(`2000` lamports), explicit Jito tip (`10000` lamports), `--mode live
--execute`, `--preset canary-v8-printcap10-small`, the new v3 run directory,
and `LIVE_TRADING_ENABLED=1` in the app environment. The preset itself refuses
to start unless both fee flags are supplied; the effective fee values are
frozen in the run fingerprint, and a restart with different fees is refused.
The original `oxfile.canary.toml` and 0.1 SOL `oxfile.canary.printcap10.toml`
remain separate definitions and are not a route to starting this canary.

Code reference: `CANARY_V8_PRINTCAP10_SMALL` in
`src/stream_lane/constants.py`, the preset validation in
`src/stream_migrate_lane.py`, live route policy in
`src/paper_bot/execution.py` and `src/stream_lane/live.py`, and the live
execution/risk paths in `src/stream_lane/engine.py` and
`src/stream_lane/persistence.py`.
