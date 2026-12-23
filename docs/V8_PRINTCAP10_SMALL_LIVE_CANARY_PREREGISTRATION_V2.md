# v8-printcap10 small live canary (0.04 SOL) — pre-registration v2

> **Superseded 2026-12-24 UTC.** This v2 pre-registration produced zero fills
> in `output/live/stream_migrate_v8_printcap10_canary02_small_v2`: its single
> entry was routed by Jupiter/Dflow through the completed Pump.fun bonding
> curve and reverted with `BondingCurveComplete` (6005) before any swap
> transfer. The directory stays on record and is never reused. The active
> small canary is
> [`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V3.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V3.md)
> with run directory `output/live/stream_migrate_v8_printcap10_canary02_small_v3`.

Status: **pre-registered 2026-12-23 UTC, before the first fill in the new run
directory.** This v2 supersedes
[`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION.md)
(v1, same day, zero fills), which remains on record with its failed entry
journal and is not reused or pooled. This document also does **not** amend,
re-tune or pool either earlier canary:

- [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md)
  (`canary-v8`, frozen after four closed live trades);
- [`V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md)
  (0.1 SOL `canary-v8-printcap10`, zero fills, stopped).

Operator requested a smaller `0.04 SOL` live smoke canary to validate the live
execution path before starting at `0.1 SOL`. It is never pooled with paper
v8-printcap10 (`stream_migrate_v8_printcap10_20261218`), `canary01`,
`canary02`, the v1 small run, v8-nocap, v8-directentry, the v4 canary, the
archive study or any other sample.

## 1. Why a v2 amendment before any fill

The v1 small canary ran at `0.04 SOL` with a `100..200 bps` slippage ladder in
`output/live/stream_migrate_v8_printcap10_canary02_small` on 2026-12-23. It was
stopped after one signed and broadcast entry attempt with **zero closed trades,
zero open positions and zero fills**:

- candidate `FqDEJXYX89u6zL48rWw7TgGStPXzJmH3sUfSCP3epump` produced one
  prepared/broadcast/failed intent sequence;
- the transaction landed at the pump-amm `BuyV2` instruction and reverted with
  Jupiter `/execute` `status=Failed code=15001 error=Slippage tolerance
  exceeded` (`meta.err = InstructionError Custom(15001)`);
- the failed signature was journaled as `live_swap_failed`; the skip counter
  folded it into `entry_quote_unavailable` because the entry loop did not
  propagate the definitive failure reason (fixed in code for this run, so
  future failed broadcasts are counted under their real reason and `prepared`
  intent rows record the `slippage_bps`);
- on-chain inspection showed the pump-amm `BuyV2` would have returned 1.45%
  fewer tokens than the prepared quote (`88,339,787,349` quoted vs
  `87,057,038,215` raw units), while the signed transaction embedded the v1
  base tolerance of 100 bps (1%); the router reverted before any fill;
- the wallet balance ended at `0.334281509 SOL`; the reverted broadcast cost
  only one network/priority fee (`0.000007 SOL`) and no swap value moved.

The 0.1 SOL `canary02` had earlier failed two entries on-chain with the same
`Slippage tolerance exceeded` error at the frozen `50..100 bps` ladder, also
with zero fills. Both the `100 bps` and `50 bps` bases were smaller than the
observed price movement between quote and landing on these fresh pump-amm
pools.

The v2 small preset therefore widens only the slippage ladder, to **500..1000
bps** (`5%` base, `10%` max; ladder levels `500, 1000`), for both entry and
exit orders. It keeps the size at `0.04 SOL`. At that size the base/max
tolerance bounds one side's slippage to at most `0.002 / 0.004 SOL`, while the
existing live guards remain in force:

- live fills are still booked from the confirmed on-chain executed amounts,
  fees and rent, not from the quote;
- the live entry premium cap still rejects a buy quote priced more than
  `+50%` over the signal print before signing;
- the symmetric `3×` price-gap guard remains;
- the `-40%` fresh-mark stop-loss still latches and retries the exact raw
  amount sale.

This is a live execution reliability amendment, not an edge claim. Everything
else inherits `canary-v8-printcap10` unchanged.

### Frozen deltas from v1 small and from `canary-v8-printcap10`

| field | `canary-v8-printcap10` | v1 small (superseded) | `canary-v8-printcap10-small` v2 |
|---|---|---|---|
| `notional_sol` | `0.1` | `0.04` | `0.04` |
| `live_max_notional_sol` | `0.1` | `0.04` | `0.04` |
| `quote_slippage_bps` | `50` | `100` | `500` |
| `quote_max_slippage_bps` | `100` | `200` | `1000` |
| `live_slippage_bps` | `50` | `100` | `500` |
| `live_max_slippage_bps` | `100` | `200` | `1000` |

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
pin the complete `canary-v8` fingerprint, the `canary-v8-printcap10` deltas and
the `canary-v8-printcap10-small` v2 deltas.

## 2. Frozen rule

| item | value |
|---|---|
| preset | `--preset canary-v8-printcap10-small` |
| app | `stream-migrate-canary-printcap10-small` |
| run directory | `/home/mdev/Programming/signals_trading_v8_printcap10_standalone/output/live/stream_migrate_v8_printcap10_canary02_small_v2` |
| superseded run directory (never reused) | `output/live/stream_migrate_v8_printcap10_canary02_small` (v1, zero fills) |
| launcher | `oxfile.canary.printcap10.small.toml` via `deploy/run_canary_secret.sh` (`LIVE_TRADING_ENABLED=1` only in that app environment) |
| signal / venue | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL`, `pool == "pump-amm"` |
| entry window / deadline | first qualifying BUY print within 150 ms |
| first-print gate | floor `>= 0.5 SOL`; cap: abandon when the first qualifying print is `>= 10 SOL` (`first_print_too_large`) |
| entry execution | prepare unsigned route → live guards → sign locally → journal → execute → confirm |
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
| paper / replay | unchanged: both live controls are off unless explicitly configured in live mode |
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

- This is a new run directory (`..._canary02_small_v2`) and a new fingerprint.
  The v1 small directory (`..._canary02_small`) is not reused or pooled; it
  remains with its zero-fill failed entry journal and its superseded
  `100..200 bps` preset. Starting v2 in the v1 directory is refused by the
  live fingerprint check; do not bypass with `--allow-legacy-state`.
- A passing v2 small canary says only that the live execution path works at
  `0.04 SOL` with `500..1000 bps` slippage and the stated guardrails. It does
  **not** authorise starting `canary02` at 0.1 SOL; switching to 0.1 SOL is a
  separate operator decision after reviewing the small sample, and must keep
  the matching pre-registered 0.1 SOL preset and run directory.
- The `500..1000 bps` ladder is wider than the frozen `canary-v8` ladder and
  was chosen to clear the observed on-chain `Slippage tolerance exceeded`
  failures (including the observed 1.45% move at 100 bps), not as a return
  parameter. A fill may execute up to the configured tolerance below the
  quote; fills are accounted from on-chain deltas and the inherited
  `<0.95` partial-fill rule still applies. Any change after this
  pre-registration, before or after fills, is a new pre-registration and a new
  run directory.
- The paper lane and this canary cannot run together on this host: both would
  use the `pumpapi` websocket and double Jupiter quote load. Keep the paper
  lane stopped while the canary runs, or stop the canary first.

## 4. Activation gates (all required)

- [ ] This document is committed on `main` **before** the first fill in the
      new run directory.
- [ ] The v2 preset/fingerprint tests and the full pytest suite pass on the
      deployed code.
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
      `output/live/stream_migrate_v8_printcap10_canary02_small_v2`.
- [ ] The paper lane is stopped on this host, and the paper comparator is
      recorded before launch.
- [ ] The operator has explicitly approved the v2 small canary launch, has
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

Additional stop conditions for this v2 pre-registration:

- stop if the canary is ever started with a strategy/fingerprint different
  from the frozen v2 preset (the lane refuses the resume; do not bypass with
  `--allow-legacy-state` on a live canary);
- stop if the run directory is not
  `output/live/stream_migrate_v8_printcap10_canary02_small_v2` or if the v1
  directory is reused;
- stop if the paper lane is found running simultaneously on this host;
- stop if a latched stop-loss remains unsold after the bounded retries/alert
  and needs operator reconciliation;
- stop if live entries continue to fail on-chain with `Slippage tolerance
  exceeded` even at `500..1000 bps` (do not edit the preset mid-run; stop and
  write a new pre-registration for any new number).

At 30 closed trades, pass only if the inherited criteria hold; otherwise fail
and do not extend or reinterpret the sample.

## 6. Never pooled

The small v2 canary is its own app, own run directory and own line in every
report. It is never merged with the v1 small run, `canary01`, `canary02`,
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
--execute`, `--preset canary-v8-printcap10-small`, the new v2 run directory,
and `LIVE_TRADING_ENABLED=1` in the app environment. The preset itself refuses
to start unless both fee flags are supplied; the effective fee values are
frozen in the run fingerprint, and a restart with different fees is refused.
The original `oxfile.canary.toml` and 0.1 SOL `oxfile.canary.printcap10.toml`
remain separate definitions and are not a route to starting this canary.

Code reference: `CANARY_V8_PRINTCAP10_SMALL` in
`src/stream_lane/constants.py`, the preset validation in
`src/stream_migrate_lane.py`, and the live execution/risk paths in
`src/stream_lane/live.py`, `src/stream_lane/engine.py` and
`src/paper_bot/execution.py`.
