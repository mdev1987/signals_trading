# v8-printcap10 small live canary (0.04 SOL) — pre-registration v4

Status: **pre-registered 2026-12-24 UTC, before the first fill in the new run
directory.** This v4 supersedes
[`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V3.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V3.md)
(v3, 11 closed live trades, stopped after operator review) and the earlier v1/v2
small attempts. All earlier small run directories remain on record with their
journals and are never reused or pooled. This document also does **not** amend,
re-tune or pool any earlier canary:

- [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md)
  (`canary-v8`, frozen after four closed live trades);
- [`V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md)
  (0.1 SOL `canary-v8-printcap10`, zero fills, still pre-registered only);
- the completed small v3 run
  `output/live/stream_migrate_v8_printcap10_canary02_small_v3`.

The v4 run is never pooled with paper v8-printcap10
(`stream_migrate_v8_printcap10_20261218`), `canary01`, `canary02`, any earlier
small run directory, v8-nocap, v8-directentry, the v4 canary, the archive study
or any other sample.

## 1. Why a v4 amendment before any fill

The v3 small canary ran at `0.04 SOL` with the `500..1000 bps` slippage ladder,
Metis-only routing and `Pump.fun Amm` route validation in
`output/live/stream_migrate_v8_printcap10_canary02_small_v3`. It completed 11
closed live trades (`5W / 6L`) and was stopped by the operator:

- realised PnL `-0.005873413 SOL` (`-1.76%` on a `0.334274509 SOL` start);
- final wallet `0.327576746 SOL`, matching RPC;
- all intents/routes validated as Metis + `Pump.fun Amm`, every closed trade
  carried `fees_known=true`, and there were no unresolved broadcasts or wallet
  mismatches.

The execution path worked as booked; the review found live entry lag and late
live exits relative to the paper rule:

- signal print to confirmed entry averaged about `1.065 s` (about `478 ms`
  quote preparation and `447 ms` sign/broadcast/confirm);
- prepared quotes averaged `+9.66%` and actual fills `+8.86%` above the signal
  print;
- live exits landed roughly `1.4–2.0 s` later than paper because the 30 s
  horizon started from fill `entry_ts` rather than the signal-print time;
- entry premium correlated with losses (`corr -0.57`); the largest losses were
  `+22.39% -> -17.25% / -0.006903 SOL`, `+17.66% -> -4.64% / -0.001857 SOL`
  and `+16.70% -> -1.19% / -0.000476 SOL`;
- quote-retry latency was about `123–162 ms` when the first quote was ready and
  about `533–613 ms` when the `400 ms` retry sleep was needed.

A diagnostic what-if over entering at the signal print was positive, but it is
not realisable and is not an edge claim. A diagnostic quote-premium cap over
the 11 v3 trades was also positive at several thresholds, but it is a tiny
small-sample observation, not a validated backtest.

The v4 amendment makes **three live-rule changes** on top of v3, keeping the
same `0.04 SOL` size, `500..1000 bps` slippage ladder, route policy and all
other inherited rules:

- tighten the live entry-premium cap from `+50%` to `+15%`
  (`live_max_entry_premium_pct=0.15`);
- reduce the live entry quote-retry sleep from `400 ms` to `150 ms`
  (`live_entry_retry_s=0.15`);
- anchor the live exit horizon to the signal print timestamp instead of fill
  confirmation (`live_exit_from_signal=true`).

The v3 run remains frozen on record and is not resumed. Its one failed final
ATA rent reclaim left about `0.00076735 SOL` rent locked in that token account;
that is an operator recovery item on the v3 wallet, not a v4 rule change.

### Frozen deltas from v3 and from `canary-v8-printcap10-small`

| field | v3 `canary-v8-printcap10-small` | v4 `canary-v8-printcap10-small-v4` |
|---|---|---|
| `notional_sol` | `0.04` | `0.04` (unchanged) |
| `live_max_notional_sol` | `0.04` | `0.04` (unchanged) |
| `quote_slippage_bps` / `quote_max_slippage_bps` | `500` / `1000` | `500` / `1000` (unchanged) |
| `live_slippage_bps` / `live_max_slippage_bps` | `500` / `1000` | `500` / `1000` (unchanged) |
| live route policy | Metis only, exclude `Pump.fun`, require `Pump.fun Amm` | unchanged |
| `live_stop_loss_pct` | `0.40` | `0.40` (unchanged) |
| `live_max_entry_premium_pct` | `0.50` | **`0.15`** |
| `live_entry_retry_s` | `0.4` | **`0.15`** |
| `live_exit_from_signal` | `false` | **`true`** |

Everything else is inherited unchanged: `mode=live`, `url` PumpAPI stream,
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
`live_reconcile_interval_s=300.0`, `live_max_fee_sol=0.0025`.

The full source of truth is `CANARY_V8_PRINTCAP10_SMALL_V4` in
`signals_trading_v8_printcap10_standalone/src/stream_lane/constants.py`; tests
pin the previously frozen presets, the v4 deltas, the live fingerprint and the
new timing/exit-anchor behavior.

## 2. Frozen rule

| item | value |
|---|---|
| preset | `--preset canary-v8-printcap10-small-v4` |
| app | `stream-migrate-canary-printcap10-small-v4` |
| run directory | `/home/mdev/Programming/signals_trading_v8_printcap10_standalone/output/live/stream_migrate_v8_printcap10_canary02_small_v4` |
| superseded/frozen run directories (never reused) | `output/live/stream_migrate_v8_printcap10_canary02_small_v3` (v3, completed), `..._canary02_small_v2` (v2, zero fills), `..._canary02_small` (v1, zero fills) |
| launcher | `oxfile.canary.printcap10.small.v4.toml` via `deploy/run_canary_secret.sh` (`LIVE_TRADING_ENABLED=1` only in that app environment) |
| signal / venue | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL`, `pool == "pump-amm"` |
| entry window / deadline | first qualifying BUY print within 150 ms |
| first-print gate | floor `>= 0.5 SOL`; cap: abandon when the first qualifying print is `>= 10 SOL` (`first_print_too_large`) |
| entry execution | prepare unsigned route → route/venue validation → live guards → sign locally → journal → execute → confirm |
| live route policy | force Metis (`excludeRouters=dflow,okx,jupiterz`), exclude completed bonding curve (`excludeDexes=Pump.fun`), require every `routePlan` hop label `Pump.fun Amm` before signing; retry `live_route_not_migrated`/`quote_no_route`/`quote_not_ready` within the 8-attempt entry-quote budget |
| live entry retry cadence | **`150 ms`** between live entry quote attempts (`live_entry_retry_s=0.15`) |
| quote guards | `entry_impact_source=price`, `entry_impact_fallback=false`, symmetric price gap 3×, paper quote ladder 500..1000 bps, impact ceiling 25% pinned but inert under source `price` |
| live entry premium cap | reject a buy quote priced more than **+15%** above the signal print (`entry_quote_premium_cap`), checked before the 3× gap guard; asymmetric; consumes no signature/broadcast when it rejects |
| exit | exact raw `entry_out_amount` sell at **signal print + 30 s horizon** (`live_exit_from_signal=true`); fresh mark within 60 s; live retries every 5 s and alerts after 12 attempts |
| live stop-loss | fresh mark `<= entry_px × (1 − 0.40)` before the horizon latches `stop_loss` (`exit_trigger_ts` / `exit_trigger_reason` persisted) and retries the sale until filled or the position is otherwise blocked; a rebound cannot cancel a failed sale |
| stake / concurrency | `0.04 SOL` notional, `max_open=1` |
| live slippage ladder | `500..1000 bps` (`500` then `1000`) for entry and exit Jupiter orders |
| close on stop | on, 30 s shutdown close deadline; unsold positions persist for restart |
| ATA rent reclaim | on after a full exit |
| caps | live max notional `0.04 SOL`, reserve `0.05 SOL`, daily realised loss cap `0.15 SOL`, wallet drift `0.05 SOL`, reconcile every `300 s` |
| fee ceiling | `0.0025 SOL` per trade (priority + Jito tip + network fee) |
| launch fees | priority `2000` lamports, Jito tip `10000` lamports, explicitly supplied by the launcher and frozen in the run fingerprint |
| paper / replay | unchanged: live-only controls are off unless explicitly configured in live mode; paper `.env` keeps `LIVE_TRADING_ENABLED=0` |
| sample window | 30 closed live trades or 3 days, whichever comes first |

### Timing and exit-anchor semantics

- The `+15%` premium cap checks the prepared buy quote price against the
  accepted signal print (`signal_px`), not against the executed fill. A quote
  above `1.15 × signal_px` is rejected before signing; a cheaper quote remains
  admissible, subject to the existing guards.
- The `150 ms` retry sleep applies only to the live entry quote loop. Paper
  keeps its own 400 ms retry cadence; the `live_entry_retry_s` value is frozen
  in the live fingerprint so a restart cannot change it silently.
- With `live_exit_from_signal=true`, a live position's horizon deadline is
  `signal_ts + horizon_ms` (the accepted signal print timestamp), instead of
  `entry_ts + horizon_ms` (fill confirmation). The same anchor applies to the
  pool-locked mark window, restored-mark timestamp sanitization, quote shadow
  windows and startup exit scheduling. A missing, malformed or future
  `signal_ts` falls back to `entry_ts`. Paper and frozen live presets keep the
  fill/entry anchor.
- The `-40%` stop-loss remains evaluated on fresh marks before the horizon; a
  latched stop-loss still exits even when the signal-anchored horizon has not
  elapsed.

## 3. Scope and caveats

- This is a new run directory (`..._canary02_small_v4`) and a new fingerprint.
  The v3 directory and its stored state/fingerprint remain untouched on record;
  v1/v2 remain on record with their zero-fill journals. Starting v4 in any
  earlier directory is refused by the live fingerprint check; do not bypass
  with `--allow-legacy-state`.
- The v4 rule changes are motivated by a single 11-trade live sample and a
  diagnostic what-if; they are not a validated edge claim. A passing v4 small
  canary says only that the live execution path works at `0.04 SOL` with the
  stated live rules. It does **not** authorise starting `canary02` at 0.1 SOL;
  switching to 0.1 SOL is a separate operator decision after reviewing the
  small sample, and requires a matching pre-registered preset and its own new
  run directory if any rule differs from its stored fingerprint.
- Data/timing changes cannot remove on-chain execution risk. A trade can still
  fail on-chain from price movement within the `500..1000 bps` tolerance; fills
  are accounted from on-chain deltas and the inherited `<0.95` partial-fill
  rule still applies. Any change after this pre-registration, before or after
  fills, is a new pre-registration and a new run directory.
- The paper lane and this canary cannot run together on this host: both would
  use the `pumpapi` websocket and double Jupiter quote load. Keep the paper
  lane stopped while the canary runs, or stop the canary first.

## 4. Activation gates (all required)

- [ ] This document is committed on `main` **before** the first fill in the
      new run directory.
- [ ] The full pytest suite passes on the deployed code, including the v4
      preset/fingerprint tests, the `+15%` premium-cap boundary, the configured
      live retry delay and the signal-anchored exit tests.
- [ ] A dedicated small hot wallet is funded with enough for notional +
      reserve + fees (about `0.33 SOL` remains on the v3 canary wallet; `0.04`
      notional leaves ample margin). Never use the paper wallet or paper
      `.env`.
- [ ] `SOLANA_RPC_URL` and wallet key are configured in the canary app
      environment; prefer encrypted `SOLANA_PRIVATE_KEY_ENC` with
      `SOLANA_KEY_PASSWORD` from `~/.config/signals_trading/canary.keypass`
      through `deploy/run_canary_secret.sh`.
- [ ] `LIVE_TRADING_ENABLED=1` exists only in the canary app environment
      (`oxfile.canary.printcap10.small.v4.toml`); the paper `.env` keeps
      `LIVE_TRADING_ENABLED=0`.
- [ ] A separate app and run directory exist:
      `stream-migrate-canary-printcap10-small-v4` and
      `output/live/stream_migrate_v8_printcap10_canary02_small_v4`.
- [ ] The paper lane is stopped on this host, and the paper comparator is
      recorded before launch.
- [ ] The operator has explicitly approved the v4 small canary launch, has
      verified the kill switch
      (`oxmgr stop stream-migrate-canary-printcap10-small-v4`), and watches the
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

Additional stop conditions for this v4 pre-registration:

- stop if the canary is ever started with a strategy/fingerprint different
  from the frozen v4 preset (the lane refuses the resume; do not bypass with
  `--allow-legacy-state` on a live canary);
- stop if the run directory is not
  `output/live/stream_migrate_v8_printcap10_canary02_small_v4` or if the v3,
  v2 or v1 small directories are reused;
- stop if the paper lane is found running simultaneously on this host;
- stop if a prepared live entry or exit is ever journaled without a validated
  `Pump.fun Amm` route, or if an on-chain failure reports a route/venue error
  such as `BondingCurveComplete` (6005) or a non-Metis router;
- stop if a latched stop-loss remains unsold after the bounded retries/alert
  and needs operator reconciliation;
- stop if live entries continue to fail on-chain with `Slippage tolerance
  exceeded` even at `500..1000 bps` (do not edit the preset mid-run; stop and
  write a new pre-registration for any new number);
- stop and write a new pre-registration if any of the `+15%` premium cap,
  `150 ms` retry sleep or signal-anchored exit horizon needs to change; never
  edit the v4 preset or run directory in place.

At 30 closed trades, pass only if the inherited criteria hold; otherwise fail
and do not extend or reinterpret the sample.

## 6. Never pooled

The small v4 canary is its own app, own run directory and own line in every
report. It is never merged with the v3/v2/v1 small runs, `canary01`,
`canary02`, paper v8-printcap10, v8-nocap, directentry, frozen v4 or any
archive study. A passing small canary never authorises live scaling on its own.

## 7. Launch configuration

```bash
# DO NOT run until all activation gates are checked and the operator approves.
oxmgr validate oxfile.canary.printcap10.small.v4.toml
oxmgr apply oxfile.canary.printcap10.small.v4.toml
oxmgr status stream-migrate-canary-printcap10-small-v4
```

`oxfile.canary.printcap10.small.v4.toml` carries the explicit priority fee
(`2000` lamports), explicit Jito tip (`10000` lamports), `--mode live
--execute`, `--preset canary-v8-printcap10-small-v4`, the new v4 run
directory, and `LIVE_TRADING_ENABLED=1` in the app environment. The preset
itself refuses to start unless both fee flags are supplied; the effective fee
values are frozen in the run fingerprint, and a restart with different fees is
refused. The original `oxfile.canary.toml`, the 0.1 SOL
`oxfile.canary.printcap10.toml` and the completed v3
`oxfile.canary.printcap10.small.toml` remain separate definitions and are not
a route to starting this canary.

Code reference: `CANARY_V8_PRINTCAP10_SMALL_V4` in
`src/stream_lane/constants.py`, the preset validation in
`src/stream_migrate_lane.py`, live route policy in
`src/paper_bot/execution.py` and `src/stream_lane/live.py`, horizon handling
in `src/stream_lane/engine.py`, `src/stream_lane/live.py`,
`src/stream_lane/persistence.py` and `src/stream_lane/quote_handling.py`, and
the live fingerprint in `src/stream_lane/persistence.py`.
