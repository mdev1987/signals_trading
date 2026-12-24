# Execution-aware paper observation

Status: **implemented in the standalone v8-printcap10 lane, off by default,
paper-only, not yet started on the VPS.** It measures the execution gap before
any strategy rule is changed. Live trading remains disabled
(`LIVE_TRADING_ENABLED=0`).

## Contract

- Additive observation only: primary paper entries, exits, marks, skips,
  balance, `trades.jsonl`, `quotes.jsonl` and the strategy fingerprint are
  unchanged. `--execution-aware-paper` is not part of `STRATEGY_KEYS`.
- Paper-only: main rejects `--execution-aware-paper` with `--mode live`, and
  the lane refuses to construct live mode with the option. No signing, no
  broadcast, no wallet access.
- Requires actual Jupiter quotes: `--quote-checks` is mandatory, and only
  quotes whose provider source is `jupiter` are accepted for the observation.
  Replay quotes are recorded as `quote_not_jupiter`, never used as fills.
- Default off: `LANE_EXECUTION_AWARE_PAPER=0` in `.env.example`; existing paper
  and replay behavior is unchanged unless explicitly enabled.

## The three metrics

Every closed paper trade is appended durably to `execution.jsonl` with all
three conventions side by side:

| field | meaning |
| --- | --- |
| `mark_pnl` | existing paper trade `pnl_sol` (feed mark with the flat paper fee) |
| `quoted_pnl` | actual Jupiter entry quote output (`outAmount`) sold through an actual Jupiter sell quote at the paper exit time; no extra fees, no slippage haircut |
| `execution_adjusted_pnl` | expected token output from an actual Jupiter buy quote taken after a sampled live signal-to-fill delay, executed at the quote's slippage threshold (`otherAmountThreshold` / `slippageBps`), sold through an actual Jupiter sell quote at exit at its threshold, minus network fee, priority fee and Jito tip per transaction, with quote failures, retries and optional modeled on-chain failures |

`mark_pnl` and `quoted_pnl` are always recorded when their inputs exist, even
if the execution-adjusted simulation fails or is exhausted; failures are
visible as null PnL plus a status (`entry_quote_unavailable`,
`quote_unavailable`, `execution_failure_exhausted`) rather than inferred.

### Entry model

- Actual Jupiter buy quote for the frozen paper `notional_sol`, taken at
  `entry_ts + sampled_latency_ms`.
- Latency is a deterministic bootstrap draw (stable per `mint:entry_ts` and
  `--execution-latency-seed`) from the 17 observed live signal-to-fill delays:
  `[722, 739, 801, 944, 1109, 1125, 1127, 1135, 1140, 1142, 1143, 1148, 1159,
  1161, 1166, 1318, 1632]` ms (mean ≈ 1101 ms, median 1140 ms).
- The executable token amount is the quote's slippage-threshold output, which
  is the minimum the bought transaction guarantees at the configured tolerance.
  The expected quote output and threshold are both audited.
- Modeled fees per landed transaction: network `0.000005 SOL`, priority
  `LANE_EXECUTION_PRIORITY_FEE_LAMPORTS` (default 2000 lamports), Jito tip
  `LANE_EXECUTION_JITO_TIP_LAMPORTS` (default 10000 lamports). A failed
  transaction pays network + priority and no tip. ATA rent (`0.00203928 SOL`)
  is reported separately because it is recoverable capital, not a swap cost.

### Exit model

- Both sell quotes are fetched concurrently at the actual paper close time:
  the primary paper entry amount for `quoted_pnl`, and the execution-adjusted
  entry threshold amount for `execution_adjusted_pnl`.
- Sell proceeds use the sell quote's slippage threshold, then subtract
  modeled exit fees with the same live-style accounting as
  `_record_live_trade`: `entry_cost = notional + entry_fee`,
  `exit_net = exit_value - exit_fee`, `pnl = exit_net - entry_cost`.
- Retries are explicit (`LANE_EXECUTION_MAX_ATTEMPTS`, default 3;
  `LANE_EXECUTION_RETRY_DELAY_MS`, default 500 ms) and every attempt is
  recorded. `LANE_EXECUTION_FAILURE_PROBABILITY` (default 0) models per-attempt
  on-chain failure deterministically. If every exit attempt fails, the row
  conservatively books the position as unsold (`exit_value_sol = 0`) with all
  incurred fees paid.

## Persistence and resume

- `execution.jsonl` is append-only and durably appended; deduplication is by
  `(mint, entry_ts)`.
- Pending entry and close observations are persisted in `state.json`
  (`execution_entries`, `execution_pending`) while the flag is enabled. On
  restart `load_state` restores them and `run` resumes pending observations.
  Rows already appended are never duplicated.
- `summary.json` carries an `execution_aware` aggregate
  (`closed`, `quoted_closed`, `execution_closed`, sums of the three PnL fields,
  and status counts).
- `state.json` from a run started without this flag is refused when the flag is
  enabled (`fresh --run-dir` required), so an old paper sample cannot be
  silently mixed with execution-aware observations.

## Validation protocol

1. Run paper only (`LIVE_TRADING_ENABLED=0`) with a fresh run directory, e.g.
   `output/paper/stream_migrate_execution_aware_YYYYMMDD`, and
   `--execution-aware-paper --quote-checks`. Never reuse or edit old canary or
   v1–v5 run directories.
2. Do not change signal logic or strategy parameters while collecting the
   execution-gap sample.
3. Report the distribution of the pairwise gaps
   `quoted_pnl - mark_pnl` and `execution_adjusted_pnl - mark_pnl`, plus the
   failure/retry statuses, per closed trade and in aggregate. Use medians and
   quantiles alongside means; quote-only marks can be stale and tail-driven.
4. Until a separate pre-registration, this is measurement only: no live
   restart, no live-rule edit, no change to frozen presets from this sample.
