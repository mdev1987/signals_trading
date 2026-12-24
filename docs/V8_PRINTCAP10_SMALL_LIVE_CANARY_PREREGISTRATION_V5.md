# v8-printcap10 small live canary (0.04 SOL) — pre-registration v5

Status: **pre-registered 2026-12-24 UTC, before the first fill in the new run
directory.** This v5 supersedes
[`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V4.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V4.md)
(v4, 2 closed live trades, `0W/2L`, stopped by the operator for review) and the
earlier v3/v2/v1 small attempts. All earlier small run directories remain on
record with their journals and are never reused or pooled. This document does
**not** amend, re-tune or pool any earlier canary:

- [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md)
  (`canary-v8`, frozen after four closed live trades);
- [`V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md`](V8_PRINTCAP10_LIVE_CANARY_PREREGISTRATION.md)
  (0.1 SOL `canary-v8-printcap10`, zero fills, still pre-registered only);
- the completed small v4 run
  `output/live/stream_migrate_v8_printcap10_canary02_small_v4`;
- the completed small v3 run
  `output/live/stream_migrate_v8_printcap10_canary02_small_v3`.

The v5 run is never pooled with paper v8-printcap10
(`stream_migrate_v8_printcap10_20261218`), `canary01`, `canary02`, any earlier
small run directory, v8-nocap, v8-directentry, the archive study or any other
sample.

## 1. Why a v5 amendment before any fill

The v4 small canary ran at `0.04 SOL` in
`output/live/stream_migrate_v8_printcap10_canary02_small_v4` with the frozen
`500..1000 bps` slippage ladder, Metis-only routing, `Pump.fun Amm` route
validation, `+15%` live entry-premium cap, `150 ms` entry retry and
signal-anchored exit horizon. It completed 2 closed live trades (`0W/2L`) and
was stopped by the operator after review:

| trade | mint | exit | return | realised PnL | actual fill premium | entry delay | fees |
|---|---|---|---:|---:|---:|---:|---|
| 1 | `Ebi2jv9RnMbPJzzZMjH3wJRZ4FC5E9CAiDQKvwm1pump` | horizon | `-3.904%` | `-0.001563761 SOL` | `+12.461%` | `1140 ms` | known |
| 2 | `DESKu8yY8L6G1zRpwTNJdJ9ruWqHyptA6YriYV2cpump` | stop-loss | `-88.212%` | `-0.035331448 SOL` | `+7.435%` | `1318 ms` | known |

Total realised PnL was `-0.036895209 SOL`. Wallet balances reconciled:
`0.327576746 SOL` before the session, `0.289902187 SOL` after it before rent
recovery, and `0.292189237 SOL` after recovering all three empty Token-2022
accounts below.

Trade 1 completed its horizon exit and reclaimed its ATA rent. Trade 2 showed
the two live robustness gaps this amendment fixes:

- the `-40%` stop-loss latched and triggered at `-65.22%`
  (`1.62556933e-7`), but the first exit failed with
  `live_swap_failed: status=Failed code=6001 error=Slippage tolerance exceeded`;
  the lane waited the full `5 s` close interval before retrying, and the retry
  filled at `5.5321312e-8` for `-88.212%`;
- the post-exit ATA reclaim failed with `live_rpc_error`, leaving
  `0.00076735 SOL` rent locked in the empty Token-2022 account.

Entry premium cap and route validation worked as intended; the losses are an
execution-robustness and tail-risk observation, not a validated edge claim.
The recurring ATA-reclaim failure was addressed operationally and in code:
all three empty Token-2022 accounts were closed on the VPS through
`LiveSolanaExecutor.close_account_and_confirm`, each returning net
`0.00076235 SOL` (`0.00076735 SOL` rent less the `0.000005 SOL` network fee):

- `5MzT9LfgDsWGGVcvoZi12GbwvDyggh2hG1zbnDVwpump`,
  signature `3izZ33PgKvRuyqGHEX1TGEvEnLrkftdQBeJahExx8m7A84NUf5QAX7RgQ8oiHagcHg5iJNmji18wQpCaJKE7paj`;
- `BhFm2CWA7wgCFpaPV9qC3A6fLmS36jcyRkfxs7TZpump`,
  signature `22J8qnkSsNcnJziwuMfm4AueR3iqdJC3ex6PvjfpzEsL1p7z4hnW9kMVhzdhDkDoK3KFXbjYKddsthMu4Q6rkG4M`;
- `DESKu8yY8L6G1zRpwTNJdJ9ruWqHyptA6YriYV2cpump`,
  signature `3WfpXyBdhHwSv3Y8m7Nd47asvFs8LDan2UtUt5gpGEjyKXNxG3N6Vf6GZPAzZ5YmLFtQY3XNQ2BCtMUBrrxzxack`.

### Code hardening included before v5

These changes are infrastructure/exit robustness, not a change to entry
selection, sizing, venue policy or the strategy edge:

- **Bounded ATA close retries:** `LiveSolanaExecutor.close_account_and_confirm`
  retries only transient RPC/transport failure reasons (for example
  `live_rpc_error`, timeout/network/http/json, blockhash, send or token-balance
  RPC failures) up to 3 attempts with a `0.25 s` delay. Every attempt rebuilds
  the close transaction with a fresh blockhash and signature; permanent
  configuration failures are not retried. `CloseResult` now preserves the
  stable `reason`, `detail` and `attempts`.
- **Reclaim journal and restart recovery:** `_reclaim_live` journals
  `state`, `reason`, `detail` and `attempts` for every outcome. Only a
  confirmed `ata_closed` or a terminal skip (`already_closed` / `not_empty`) is
  treated as done; `failed` / `unconfirmed` / exception rows remain
  non-terminal so the next startup re-queues the mint and re-checks the
  balance before closing.
- **Fast exit retry and ladder escalation (live-only, opt-in):** after a
  definitive exit failure such as `live_swap_failed`, the next exit attempt
  can use a shorter retry interval (`--live-exit-retry-s`, `0.5 s` in v5) and
  start at the next rung of the frozen slippage ladder
  (`--live-exit-slippage-escalation`, `500 -> 1000 bps`). The chosen rung and
  last failure reason are persisted on the position, so a restart keeps the
  widened tolerance. Ambiguous exit broadcasts remain `unknown`, set
  `live_blocked_reason=unresolved_<reason>` and are never retried or sold
  twice.
- **Backward-compatible defaults:** `live_exit_retry_s=0.0` and
  `live_exit_slippage_escalation=False` are pinned in earlier presets, so
  their rules stay unchanged and only v5 turns both on. A changed live rule
  still requires a new preset, fingerprint and fresh run directory.

### Frozen deltas from v4 and from `canary-v8-printcap10-small-v4`

| field | v4 `canary-v8-printcap10-small-v4` | v5 `canary-v8-printcap10-small-v5` |
|---|---|---|
| `notional_sol` | `0.04` | `0.04` (unchanged) |
| `live_max_notional_sol` | `0.04` | `0.04` (unchanged) |
| `quote_slippage_bps` / `quote_max_slippage_bps` | `500` / `1000` | `500` / `1000` (unchanged) |
| `live_slippage_bps` / `live_max_slippage_bps` | `500` / `1000` | `500` / `1000` (unchanged) |
| live route policy | Metis only, exclude `Pump.fun`, require `Pump.fun Amm` | unchanged |
| `live_stop_loss_pct` | `0.40` | `0.40` (unchanged) |
| `live_max_entry_premium_pct` | `0.15` | `0.15` (unchanged) |
| `live_entry_retry_s` | `0.15` | `0.15` (unchanged) |
| `live_exit_from_signal` | `true` | `true` (unchanged) |
| `live_exit_retry_s` | `0.0` | **`0.5`** |
| `live_exit_slippage_escalation` | `false` | **`true`** |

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

The full source of truth is `CANARY_V8_PRINTCAP10_SMALL_V5` in
`signals_trading_v8_printcap10_standalone/src/stream_lane/constants.py`; tests
pin the previously frozen presets, the v4 deltas, the v5 deltas, the whole live
fingerprint, transient close retry/reason preservation, startup reclaim retry,
fast retry/escalation, ambiguous-broadcast safety and the frozen defaults.

## 2. Frozen rule

| item | value |
|---|---|
| preset | `--preset canary-v8-printcap10-small-v5` |
| app | `stream-migrate-canary-printcap10-small-v5` |
| fresh run directory | `/home/mdev/Programming/signals_trading_v8_printcap10_standalone/output/live/stream_migrate_v8_printcap10_canary02_small_v5` |
| superseded/frozen run directories (never reused) | `output/live/stream_migrate_v8_printcap10_canary02_small_v4` (v4, completed), `..._canary02_small_v3` (v3, completed), `..._canary02_small_v2` (v2, zero fills), `..._canary02_small` (v1, zero fills) |
| launcher | `oxfile.canary.printcap10.small.v5.toml` via `deploy/run_canary_secret.sh` (`LIVE_TRADING_ENABLED=1` only in that app environment) |
| signal / venue | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL`, `pool == "pump-amm"` |
| entry window / deadline | first qualifying BUY print within 150 ms |
| first-print gate | floor `>= 0.5 SOL`; cap: abandon when the first qualifying print is `>= 10 SOL` (`first_print_too_large`) |
| entry execution | prepare unsigned route → route/venue validation → live guards → sign locally → journal → execute → confirm |
| live route policy | force Metis (`excludeRouters=dflow,okx,jupiterz`), exclude completed bonding curve (`excludeDexes=Pump.fun`), require every `routePlan` hop label `Pump.fun Amm` before signing; retry `live_route_not_migrated`/`quote_no_route`/`quote_not_ready` within the 8-attempt entry-quote budget |
| live entry retry cadence | `150 ms` between live entry quote attempts (`live_entry_retry_s=0.15`) |
| quote guards | `entry_impact_source=price`, `entry_impact_fallback=false`, symmetric price gap 3×, paper quote ladder 500..1000 bps, impact ceiling 25% pinned but inert under source `price` |
| live entry premium cap | reject a buy quote priced more than **+15%** above the signal print (`entry_quote_premium_cap`), checked before the 3× gap guard; asymmetric; consumes no signature/broadcast when it rejects |
| exit | exact raw `entry_out_amount` sell at **signal print + 30 s horizon** (`live_exit_from_signal=true`); fresh mark within 60 s; live retries every 5 s and alerts after 12 attempts |
| live exit fast retry | after a definite exit execution failure, retry after **`0.5 s`** (`live_exit_retry_s=0.5`) while the position remains open; non-definitive failures keep the normal retry interval and ambiguous broadcasts stay blocked |
| live exit slippage escalation | after a definite exit failure, the next exit quote starts at the next frozen ladder rung (`500 -> 1000 bps`) and is persisted on the position (`live_exit_slippage_escalation=true`); capped at the ladder maximum |
| live stop-loss | fresh mark `<= entry_px × (1 − 0.40)` before the horizon latches `stop_loss` (`exit_trigger_ts` / `exit_trigger_reason` persisted) and retries the sale until filled or the position is otherwise blocked; a rebound cannot cancel a failed sale |
| stake / concurrency | `0.04 SOL` notional, `max_open=1` |
| live slippage ladder | `500..1000 bps` (`500` then `1000`) for entry and exit Jupiter orders |
| close on stop | on, 30 s shutdown close deadline; unsold positions persist for restart |
| ATA rent reclaim | on after a full exit; transient RPC close failures retried up to 3 times with fresh blockhash/signature; failed/unconfirmed rows retried on restart |
| caps | live max notional `0.04 SOL`, reserve `0.05 SOL`, daily realised loss cap `0.15 SOL`, wallet drift `0.05 SOL`, reconcile every `300 s` |
| fee ceiling | `0.0025 SOL` per trade (priority + Jito tip + network fee) |
| launch fees | priority `2000` lamports, Jito tip `10000` lamports, explicitly supplied by the launcher and frozen in the run fingerprint |
| paper / replay | unchanged: live-only controls are off unless explicitly configured in live mode; paper `.env` keeps `LIVE_TRADING_ENABLED=0` |
| sample window | 30 closed live trades or 3 days, whichever comes first |

### Exit retry and escalation semantics

- A definitive exit execution failure (for example an on-chain
  `live_swap_failed` with `Slippage tolerance exceeded`) records its stable
  `reason` and `detail` in the failed intent row, persists the failure state on
  the position and allows the next attempt after `live_exit_retry_s=0.5`
  instead of the normal `5 s` interval.
- With `live_exit_slippage_escalation=true`, the next exit quote starts at the
  next rung of the frozen ladder and may still widen within the remaining
  ladder. The widened rung is persisted as `exit_slippage_bps`, so a restart
  after a failed stop-loss keeps the wider tolerance until the position closes.
- `live_exit_retry_s` and `live_exit_slippage_escalation` are in
  `LIVE_STRATEGY_KEYS`, frozen in the live fingerprint; a restart cannot change
  them silently. The earlier presets pin `0.0` and `false`.
- An ambiguous exit outcome (for example a timeout before confirmation) remains
  `unknown`, sets `live_blocked_reason=unresolved_<reason>` and is never
  fast-retried or sold a second time. Reconciliation still decides the outcome
  before any operator recovery.

### Reclaim semantics

- `close_account_and_confirm` re-checks the token balance before each attempt
  and never touches a non-empty account (`not_empty` is terminal). A missing
  account is terminal `already_closed`. Transient RPC failures are retried up
  to 3 times with a fresh blockhash and new signed transaction; permanent
  configuration failures are not retried.
- `failed`, `unconfirmed` and exception outcomes are journaled as
  non-terminal `ata_close_failed` with `state`, `reason`, `detail` and
  `attempts`. On startup `_pending_reclaim_mints` re-queues those mints (but
  not open positions), while confirmed `ata_closed` and terminal
  `ata_close_skipped` (`already_closed` / `not_empty`) rows are done.

## 3. Scope and caveats

- This is a new run directory (`..._canary02_small_v5`) and a new fingerprint.
  The v4, v3, v2 and v1 directories and their stored state/fingerprints remain
  untouched on record; starting v5 in any earlier directory is refused by the
  live fingerprint check. Do not bypass with `--allow-legacy-state`.
- The v5 changes are motivated by a single 2-trade live sample and one
  recurring ATA-reclaim failure; they are not a validated edge claim. A passing
  v5 small canary says only that the live execution and exit/reclaim
  maintenance path works at `0.04 SOL` with the stated live rules. It does
  **not** authorise starting `canary02` at 0.1 SOL; switching is a separate
  operator decision after reviewing the small sample, and requires a matching
  pre-registered preset and its own new run directory if any rule differs from
  its stored fingerprint.
- Data/timing changes and retries cannot remove on-chain execution risk. A
  trade can still fail on-chain at the ladder maximum, and fills are accounted
  from on-chain deltas under the inherited `<0.95` partial-fill rule. Any
  change after this pre-registration, before or after fills, is a new
  pre-registration and a new run directory.
- The paper lane and this canary cannot run together on this host: both would
  use the `pumpapi` websocket and double Jupiter quote load. Keep the paper
  lane stopped while the canary runs, or stop the canary first.

## 4. Activation gates (all required)

- [ ] This document is committed on `main` **before** the first fill in the
      new run directory.
- [ ] The full pytest suite passes on the deployed code, including the v5
      preset/fingerprint tests, transient ATA close retry tests, reclaim
      journal/restart tests, fast exit retry/escalation tests and
      ambiguous-broadcast safety tests.
- [ ] A dedicated small hot wallet is funded with enough for notional +
      reserve + fees (the canary wallet holds `0.292189237 SOL` after the
      three recovered ATA rents; `0.04 SOL` notional leaves ample margin).
      Never use the paper wallet or paper `.env`.
- [ ] `SOLANA_RPC_URL` and wallet key are configured in the canary app
      environment; prefer encrypted `SOLANA_PRIVATE_KEY_ENC` with
      `SOLANA_KEY_PASSWORD` from `~/.config/signals_trading/canary.keypass`
      through `deploy/run_canary_secret.sh`.
- [ ] `LIVE_TRADING_ENABLED=1` exists only in the canary app environment
      (`oxfile.canary.printcap10.small.v5.toml`); the paper `.env` keeps
      `LIVE_TRADING_ENABLED=0`.
- [ ] A separate app and fresh run directory exist:
      `stream-migrate-canary-printcap10-small-v5` and
      `output/live/stream_migrate_v8_printcap10_canary02_small_v5` (must be
      absent/fresh; never reuse v4/v3/v2/v1 directories).
- [ ] The paper lane is stopped on this host, and the paper comparator is
      recorded before launch.
- [ ] All earlier canary apps are stopped.
- [ ] The operator has explicitly approved the v5 small canary launch, has
      verified the kill switch
      (`oxmgr stop stream-migrate-canary-printcap10-small-v5`), and watches the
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

Additional stop conditions for this v5 pre-registration:

- stop if the canary is ever started with a strategy/fingerprint different
  from the frozen v5 preset (the lane refuses the resume; do not bypass with
  `--allow-legacy-state` on a live canary);
- stop if the run directory is not
  `output/live/stream_migrate_v8_printcap10_canary02_small_v5` or if the v4,
  v3, v2 or v1 small directories are reused;
- stop if the paper lane is found running simultaneously on this host;
- stop if a prepared live entry or exit is ever journaled without a validated
  `Pump.fun Amm` route, or if an on-chain failure reports a route/venue error
  such as `BondingCurveComplete` (6005) or a non-Metis router;
- stop if an ambiguous exit failure produces an `unknown` intent, a second
  sell, or any `live_blocked_reason` other than the expected unresolved state;
  reconcile the wallet manually and do not force a retry;
- stop if a latched stop-loss remains unsold after the bounded retries/alert,
  including after a definitive failure at the widened `1000 bps` rung, and
  needs operator reconciliation;
- stop if an ATA reclaim remains failed/unconfirmed across bounded retries and
  a restart, or requires manual operator rent recovery; record the signatures
  and do not edit the v5 preset or run directory in place;
- stop if live entries continue to fail on-chain with `Slippage tolerance
  exceeded` even at `500..1000 bps` (do not edit the preset mid-run; stop and
  write a new pre-registration for any new number);
- stop and write a new pre-registration if any of the `+15%` premium cap,
  `150 ms` entry retry, signal-anchored exit horizon, `0.5 s` fast exit retry
  or ladder escalation needs to change; never edit the v5 preset or run
  directory in place.

At 30 closed trades, pass only if the inherited criteria hold; otherwise fail
and do not extend or reinterpret the sample.

## 6. Never pooled

The small v5 canary is its own app, own run directory and own line in every
report. It is never merged with the v4/v3/v2/v1 small runs, paper
v8-printcap10, `canary01`, `canary02`, v8-nocap, directentry or any archive
study. A passing small canary never authorises live scaling on its own.

## 7. Launch configuration

```bash
# DO NOT run until all activation gates are checked and the operator approves.
oxmgr validate oxfile.canary.printcap10.small.v5.toml
oxmgr apply oxfile.canary.printcap10.small.v5.toml
oxmgr status stream-migrate-canary-printcap10-small-v5
```

`oxfile.canary.printcap10.small.v5.toml` carries the explicit priority fee
(`2000` lamports), explicit Jito tip (`10000` lamports), `--mode live
--execute`, `--preset canary-v8-printcap10-small-v5`, the fresh v5 run
directory, and `LIVE_TRADING_ENABLED=1` in the app environment. The preset
itself refuses to start unless both fee flags are supplied; the effective fee
values are frozen in the run fingerprint, and a restart with different fees is
refused. The original `oxfile.canary.toml`, the 0.1 SOL
`oxfile.canary.printcap10.toml`, the completed v3
`oxfile.canary.printcap10.small.toml` and the completed v4
`oxfile.canary.printcap10.small.v4.toml` remain separate definitions and are
not a route to starting this canary.

Code reference: `CANARY_V8_PRINTCAP10_SMALL_V5` in
`src/stream_lane/constants.py`, the preset validation in
`src/stream_migrate_lane.py`, close retry and explicit exit slippage in
`src/paper_bot/execution.py`, fast exit retry/escalation and reclaim
journal/startup recovery in `src/stream_lane/live.py`, position state in
`src/stream_lane/models.py`, and persistence/fingerprinting in
`src/stream_lane/persistence.py`.
