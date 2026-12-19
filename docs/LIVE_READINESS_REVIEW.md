# Live-readiness review — stream migrate lane (v4)

Status: **adapter implemented, not live-authorised.** Review date 2026-12-03;
adapter status added 2026-12-04 (§7.1). The forward paper validation of the same
config failed, so live remains on hold. This document changes no code, no
threshold and no sample. The v8 forward sample was stopped early on 2026-12-11
at 37 of 300 closes (PnL −0.0561 SOL, PF 0.80); live remains not authorised.

## 1. Verdict

**The edge passed its paper checkpoint; the execution adapter is implemented
but not live-authorised.** A forward paper validation of the identical v4
config failed (86 trades, −0.5040 SOL), so live remains on hold even though the
adapter is built.

- `src/stream_migrate_lane.py` now has a live path: `--mode live` additionally
  requires `--execute` and `LIVE_TRADING_ENABLED=1`, and entries use a
  **prepare → guard → execute** split. Paper remains the default and never signs
  or broadcasts.
- `LiveSolanaExecutor` in `src/paper_bot/execution.py` builds unsigned orders
  (`prepare_buy` / `prepare_sell_raw`), the lane runs the v3 guard, and only then
  calls `execute_prepared`; a rejected guard costs one quote and never SOL (G1
  closed).
- G3 (live exit failure policy) and G5 (a pre-registered latency ceiling) remain
  **partial** — see §7.1.
- Recommendation: do not enable live on this evidence. If it is revisited, close
  G3/G5, re-run the forward paper validation, then run a pre-registered canary
  at canary size. Do not jump from 0.1 SOL paper size to production size.

## 2. Evidence under review

v4 checkpoint (2026-12-03, 300 closed): **+2.0565 SOL**, PF **1.92**, 64.7 %
wins, median +7.14 %, `tail40` **5.0 %** (15), `cat` 1.67 % (5), 0 open, 0 forced
closes. It passed the pre-registered rule. The caveats carried into this review:

- `tail40` 5.0 % vs v3 10.0 % is directional, **not significant** (Fisher
  two-sided p = 0.18).
- Quote-marked total is +5.21 SOL, but 55 low-ratio entries
  (quote/feed < 0.8) contribute +3.87 SOL; the core (n = 244,
  quote/feed ≥ 0.8) is **+1.44 SOL, PF 1.63**.
- The sample is 300 trades over ~29 h at one 0.1 SOL size. It is evidence about
  the signal, not about live execution.

This review therefore treats **live execution quality as the risk**, not the
signal.

## 3. What exists today

| piece | what it does | state |
|---|---|---|
| `stream_migrate_lane.py` | PumpAPI `migrate` trigger, 30 SOL gate, 5 s entry window, 30 s horizon, paper ledger, Jupiter quote audit, Telegram, state persistence; live path prepares unsigned, guards, then executes | paper by default; `--mode live` requires `--execute` and `LIVE_TRADING_ENABLED=1` |
| `LiveSolanaExecutor` (`paper_bot/execution.py`) | Jupiter Swap V2 `GET /order` → local sign with `solders` → `POST /execute`; executed amounts used for fill accounting | unit-tested with mocked HTTP; used by the lane's prepare/execute live adapter; no production track record |
| `LiveQuoteProvider` | adapts the executor to the old engine's `entry_quote` / `exit_quote` interface | still executes inside `entry_quote`; kept for the old engine, not used by the migrate lane |
| `paper_bot` engine | daily loss cap, risk-state persistence, recovery, reports | exists for the retired channel lane; not wired to the migrate lane |
| `.env` | `SOLANA_PRIVATE_KEY`, `SOLANA_RPC_URL`, `JUPITER_API_KEY`, `LIVE_TRADING_ENABLED` | VPS only; never printed or committed |

Already safe by construction:

- The paper lane never imports or calls the signing path.
- Live requires `--mode live`, `--execute` **and** `LIVE_TRADING_ENABLED=1`; the
  config fails closed on a missing key or RPC URL.
- The private key is used only to sign the Jupiter transaction and is never
  logged; the signing error paths do not echo payloads.
- `_guard` enforces a per-trade notional cap and an optional mint allowlist.
- Fill accounting uses the **executed** input/output amounts, not the quote.
- The slippage ladder is bounded by `max_slippage_bps` (default 10 %).

## 4. Gap register

Severity: **C**ritical blocks any live trade; **H**igh must be closed before the
canary; **M**edium should be closed or explicitly accepted.

The statuses in this table are the **original 2026-12-03 review**; §7.1 records
what the adapter now closes. G3 and G5 are still partial.

| id | sev | gap | why it matters | required before canary |
|---|---|---|---|---|
| G1 | **C** | **Guard runs after the fill.** `LiveQuoteProvider.entry_quote` buys immediately, while `_quoted_open` checks impact/price-gap **after** the quote returns. | A route the v3 guard would reject would already have spent SOL. | Split into `prepare()` (unsigned `/order`, returns quote) → guard → `execute()` (sign + `/execute`). Only execute after the guard passes. |
| G2 | **C** | **Retries can double-buy.** `_quoted_open` loops up to 8 times inside 5 s; an execute-on-quote provider would buy on each success. `_execute` also treats a broadcast timeout as an error without reconciling. | Double spend and untracked positions; the worst live failure mode. | Persist an intent (`requestId`, mint, ts, notional) **before** broadcast; on timeout reconcile by signature / token balance before any retry; make retries idempotent per intent. |
| G3 | **H** | **The exit is a mark, not a sell.** The paper lane closes on the feed mark at `entry + 30 s`; live must actually sell then. There is no failed-sell policy. | Paper PnL is not live PnL; a position can be left unsold. | Live close task at the horizon; sell the exact raw amount; explicit `sold` / `partial` / `failed` / `unknown` states; bounded retry with a widening cap; alert on failure. |
| G4 | **H** | **Accounting mismatch.** Paper applies 1.25 %/side to the feed price; live pays AMM fee, price impact, slippage, priority fee and gas. | The canary PnL would be misstated. | Use executed SOL in/out plus actual fees; no synthetic 1.25 % overlay; report quote vs fill vs feed per trade. |
| G5 | **H** | **Latency is unmeasured.** The paper `delay_ms` (median 85 ms) is feed-to-quote, not order-to-confirmation. The entry window is 5 s. | A slow order/sign/execute misses the window or fills far worse. | Measure `order → signed → confirmed` p50/p90 per trade; pre-register a ceiling and abort the entry above it. |
| G6 | **H** | **No balance or gas pre-check.** `_guard` checks the notional cap only; it relies on Jupiter to fail on insufficient SOL. | A buy can leave no SOL to pay for the exit. | Wallet SOL check plus rent/gas reserve before entry; `max_open`; daily loss cap; block entries below the reserve. |
| G7 | **M** | **Operational single-instance gap.** No OS lock/pidfile; two lane processes with the same key would double-trade. A SIGTERM persists state but does not close live positions. | Double-run, or an open on-chain position with no supervisor. | `flock`/pidfile; close-only supervisor on stop; on startup reconcile `state.json` against on-chain balances and open positions. |
| G8 | **M** | **Sell uses float tokens.** `LiveSolanaExecutor.sell` converts `size_tokens` to raw units; the lane already has the exact raw `entry_out_amount`. | Rounding/dust can make the sell differ from the bought amount. | Sell by exact raw amount from the fill; keep the float path only as a fallback. |
| G9 | **M** | **Slippage ladder can widen to 10 %.** | The fill can exceed the cost the paper sample measured, and the guard only sees the quote. | Cap the canary ladder (for example 50 → 100 bps); pre-register it; log and alert every widened fill. |
| G10 | **M** | **No live reconciliation.** | Balance and state can drift silently. | Per-trade audit row (quote, fill, signature, fees, latency); daily wallet-vs-state reconciliation; Telegram alert on mismatch. |

## 5. Minimum live adapter

Keep the frozen signal, gate, entry window, horizon and guards. Change only the
execution plumbing:

```
prepare(mint, notional) -> PreparedOrder
    GET /order with taker, amount, slippage
    returns unsigned transaction + requestId, inAmount, outAmount,
    priceImpactPct, router, effective slippage
    (nothing signed, nothing broadcast)

guard(PreparedOrder, feed_px)
    reuse _entry_quote_rejection: impact <= 25 %, quote/feed within 3x

execute(PreparedOrder) -> LiveFill
    persist intent first
    sign with solders, POST /execute
    on ambiguous timeout: reconcile signature/balance, never blind retry

sell_raw(mint, raw_amount, ...) -> LiveFill
    exact raw token amount at entry + 30 s
```

This split is implemented in `stream_migrate_lane.py` /
`paper_bot/execution.py`; §7.1 records the per-gap status.

Integration rules:

- **Entry** may execute only after both the guard and the wallet/gas check pass.
- **Exit** is a real sell at the horizon; live PnL comes from executed amounts,
  not the feed mark.
- **Ledger** is the real wallet: actual SOL in/out, gas and priority fees. Keep
  the paper ledger only for the paper sample.
- **Risk**: per-trade notional cap, `max_open`, daily loss cap, minimum SOL
  reserve, optional allowlist.
- **Stop**: `SIGUSR1` blocks new entries and keeps exits; `SIGTERM` must either
  keep a close-only loop or sell everything before exit. Never leave an open
  position with no supervisor.

## 6. Canary pre-registration (proposal — not active)

This section is a proposal. It becomes active only when committed before the
first live trade, in its own run directory, never pooled with paper v4. The
committed pre-registration is
[`CANARY_PREREGISTRATION.md`](CANARY_PREREGISTRATION.md) (2026-12-04); it is
**not active** and no live trade has been made. Activation is **on hold**: the
forward paper validation of the same config failed (86 trades, −0.5040 SOL,
PF 0.561, `tail40` 9.3 %), so the edge did not reproduce forward even though
the execution adapter is ready.

- **Scope**: same rule `scanner_pumpfun_amm_migrate_liquidity_v1`, same signal,
  30 SOL gate, 5 s window, 30 s horizon, v3 guards. The only change is live
  execution.
- **Size**: **0.02 SOL/trade**, `max_open 3`, maximum exposure 0.06 SOL.
  Fund the dedicated wallet with 0.5 SOL (buffer for gas and one stuck exit).
- **Risk caps**: daily realised loss cap 0.05 SOL; minimum wallet reserve
  0.05 SOL; slippage 50 bps widening to at most 100 bps; priority fee set
  explicitly.
- **Sample**: 50 closed live trades or 7 days, whichever comes first. No
  threshold changes during the canary.
- **Primary endpoints**:
  1. buy confirmation rate and sell confirmation rate (target ≥ 95 % each);
  2. executed-fill PnL and PF after all fees;
  3. `tail40` on executed fills;
  4. order → confirmation latency p50/p90;
  5. count of `unknown` / unreconciled states (target zero).
- **Pass to continue**: ≥ 95 % confirmed both sides, zero unexplained unknown
  states, executed PnL > 0, PF ≥ 1.20, `tail40` ≤ 17 %, drawdown inside the cap.
- **Stop immediately**: any double-spend, any position that cannot be sold,
  wallet/state mismatch, or the daily loss cap.
- **Never pool** the canary with paper v4 or with v1/v2/v3.

## 7. Definition of done for the adapter

- [x] `prepare` / `guard` / `execute` split, with a test proving a rejected
      guard never signs or broadcasts.
- [x] Idempotent intent handling: a simulated `/execute` timeout does not
      double-buy.
- [x] Exit sells the exact raw amount; an unknown exit is reported and never
      retried blindly.
- [x] Wallet balance + gas reserve checked before every entry.
- [x] Single-instance lock and startup intent reconciliation.
- [x] Live audit row per trade: quote, fill, signature, fees, latency.
- [x] Daily wallet-vs-ledger reconciliation with a mismatch alert.
- [x] Close-only shutdown supervisor on `SIGTERM`, bounded and resumable.
- [x] Canary pre-registration committed before the first live trade
      (`CANARY_PREREGISTRATION.md`, 2026-12-04; activation on hold).
- [ ] A named operator watches the first session; kill switch tested.

## 7.1 Adapter implementation status (2026-12-04)

Implemented paper-first. Paper is still the default and its behaviour is
pinned by the existing tests (994 passing). Live is not enabled anywhere:
`--mode live` additionally needs `--execute` **and**
`LIVE_TRADING_ENABLED=1`.

| gap | status | where / what remains |
|---|---|---|
| G1 | **closed** | `LiveSolanaExecutor.prepare_buy` / `prepare_sell_raw` build the unsigned order; the lane runs `_entry_quote_rejection`, then `execute_prepared`. `test_guard_rejection_costs_one_quote_and_no_execution` proves zero execution. |
| G2 | **closed for entries** | `intents.jsonl` records `prepared → broadcast → confirmed/failed/unknown`; the local signature is persisted before `POST /execute`. A timeout is reconciled via `getSignatureStatuses`. A confirmed signature is then rebuilt from `getTransaction` SOL/token balance deltas; if those are unreadable the state is `confirmed_unverified`, and `not_found`/`unknown`/`confirmed_unverified` block new entries instead of retrying. A success response that omits either wallet executed amount (`totalInputAmount` / `totalOutputAmount`) raises `live_missing_executed_amounts` instead of substituting the route-result amounts or the prepared quote, and takes the same delta-recovery path. A 200 response without a `status` field is treated as ambiguous (`live_execute_result_failed`) rather than accepted; live orders send `broadcastFeeType=exactFee` when a priority fee or Jito tip is configured so those amounts are not treated as caps. The broadcast signature is captured per execution, so overlapping entry/exit orders cannot reconcile each other. HTTP 5xx/408/429 after a broadcast is treated as ambiguous and reconciled; only 4xx is definitive. |
| G3 | **partial** | The 30 s exit is a real sell of `entry_out_amount` (raw units) and retries every 5 s while the position is sellable. `fill_ratio` flags a partial fill on the trade, but sizing still assumes the full quote; an unresolved exit blocks retries for operator reconciliation. |
| G4 | **closed** | Live PnL is `(exit − exit_fee) − (entry + entry_fee)`. Recovered fills use the transaction's own token delta for size and SOL delta net of the cluster fee, the configured Jito tip and token-account rent, so no SOL movement is counted as both trade value and fee. Rent is read from the actual token-account lamport change, not a fixed estimate, kept out of trade PnL, and carried in the wallet ledger and in-memory balance so open ATAs do not look like losses. A fee lookup that fails is marked `fees_known=false`; rent is marked `rent_known=false` when its balances are unavailable. |
| G5 | **partial** | Quote latency (`latency_ms`), local signing time (`sign_ms`) and broadcast time (`broadcast_ms`) are recorded on every fill and in `intents.jsonl`. A pre-registered normal/latency ceiling is still missing before the canary. |
| G6 | **closed** | The entry preflight requires `notional + reserve + priority fee + tip + network fee + ATA rent`, so fixed costs cannot consume the reserve. `--live-max-fee-sol` (canary 0.0025 SOL) caps priority + tip + network fee at startup; `max_open`, the per-trade cap and the daily realised-loss cap are enforced. |
| G7 | **closed** | `flock` on `run_dir/lane.lock`, taken in paper and live mode; startup recovers confirmed intents and refuses to sell an ambiguous one. A bounded close-only supervisor runs on `SIGTERM` (`--live-close-on-stop`, default on), and positions it cannot sell are persisted for the next start. `--preset canary-v8` pins the reconcile interval, drift threshold, fee budget and close-on-stop deadline, so a forwarded flag cannot weaken them. The live fingerprint includes the signer public key, mint allowlist and provider URL/timeouts, so a resume with another wallet or endpoint is refused. A pending entry is marked in flight across sign/broadcast/reconcile so the 250 ms tick loop cannot expire it, and a confirmed fill is booked idempotently on its signature even if the pending disappeared. Shutdown drains in-flight close tasks and tracked RPC refreshes before closing the executor. `summary.json` is replaced atomically and the monitor tolerates a transient read error. A recovered fill is journaled as a full confirmed row (value, fee, rent), so a restart after a crash accounts it instead of writing off a zero fee. |
| G8 | **closed** | `prepare_sell_raw` sends the exact raw amount; the float path remains only for callers of `sell()`. |
| G9 | **closed** | The lane passes `live_max_slippage_bps` (default 100) to the executor; the CLI refuses a ladder above 10,000 bps. |
| G10 | **closed** | Every live intent and trade carries signature, request id, amounts and quote. `--live-reconcile-interval-s` compares the chain balance with the process ledger; drift beyond `--live-wallet-drift-sol` blocks entries and sends an alert. |

The canary in section 6 remains a **proposal**. No live mode was enabled, no key
was read by the lane during tests, and no transaction was signed or broadcast.

## 7.2 Failure normalization pass (2026-12-16)

The adapter's semantics were unchanged; the error surface was closed. The
executor now converts metadata `QuoteError`s, malformed HTTP/JSON/RPC payloads
and unexpected transport exceptions into stable `live_*` reasons, rejects
non-finite or malformed numeric configuration at startup, and treats a
pre-broadcast journal failure as a definite no-broadcast. Encrypted-key unlock
failures (wrong password, no terminal, missing crypto backend or unexpected
error) are `live_key_unlock_failed`, not a traceback. A confirmed fill is
never lost because its fee or confirmed-journal lookup failed. An unexpected
exception after the broadcast starts is ambiguous and reconciled, never retried
blindly.

The lane's live tasks (`_quoted_open_live`, `_execute_live_prepared`,
`_close_live`, `_reclaim_live`, `_reconcile_wallet`, `_refresh_live_balance`,
`_attach_fee`, `_open_live` and tracked task callbacks) now catch and log
unexpected errors, fail closed, and preserve the existing blocks:
`unresolved_*` for an ambiguous broadcast, `live_entry_record_failed` for an
unbookable confirmed entry, and `unresolved_live_exit_record` for an unbookable
confirmed exit. A malformed entry guard or persisted exit amount is a stable
skip (`entry_quote_invalid`, `live_exit_bad_amount`) and leaves the position on
the book. Tick-loop and shutdown state-write failures are logged rather
than fatal; startup and `main` configuration failures exit with a clean
`SystemExit`. The full suite is **1,172 passed, 111 subtests passed**, with
mocked execution only. G3 and G5 remain partial; this pass does not authorise
live trading.

## 8. Decision

The adapter was built (section 5) and G1/G2/G4/G6–G10 are closed (§7.1). Live is
still **not** enabled, for two reasons:

1. G3 and G5 remain partial: the live sell's failure policy is not final, and
   there is no pre-registered latency ceiling.
2. The forward paper validation of the same v4 config failed (86 trades,
   −0.5040 SOL, PF 0.561), so the paper edge has not reproduced forward.

No keys are read, no transaction is signed, and no live mode is enabled by this
review.
