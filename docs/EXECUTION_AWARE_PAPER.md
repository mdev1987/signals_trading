# Execution-aware paper observation

Status: **implemented in the standalone v8-printcap10 lane, off by default,
paper-only.** It measures the execution gap before any strategy rule is
changed. Live trading remains disabled (`LIVE_TRADING_ENABLED=0`); only a
paper-mode run is used for observation.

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

## The metrics

Every closed paper trade is appended durably to `execution.jsonl` with three
primary conventions side by side plus an expected-output variant:

| field | meaning |
| --- | --- |
| `mark_pnl` | existing paper trade `pnl_sol` (feed mark with the flat paper fee) |
| `quoted_pnl` | actual Jupiter entry quote output (`outAmount`) sold through the primary paper exit quote's actual Jupiter sell quote at the paper exit time (reused, not re-requested); no extra fees, no slippage haircut |
| `execution_adjusted_pnl` | conservative path: actual Jupiter buy quote taken after a sampled live signal-to-fill delay, executed at the quote's slippage threshold (`otherAmountThreshold` / `slippageBps`), sold through an actual Jupiter sell quote taken after a sampled live exit delay at its threshold, minus network fee, priority fee and Jito tip per transaction, with quote failures, retries and optional modeled on-chain failures |
| `execution_expected_pnl` | same execution path using each quote's expected output (`outAmount`) instead of the conservative slippage threshold, reported separately |

`mark_pnl` and `quoted_pnl` are always recorded when their inputs exist, even
if the execution-adjusted simulation fails or is exhausted; failures are
visible as null PnL plus a status (`entry_quote_unavailable`,
`quote_unavailable`, `quote_budget_exhausted`, `deferred_for_primary_quote`,
`observer_quote_concurrency_timeout`, `primary_exit_quote_missing`,
`execution_failure_exhausted`,
`entry_observation_unavailable_after_restart`,
`exit_observation_unavailable_after_restart`) rather than inferred. A skipped
or incomplete observation is never recorded as a zero fill.
`execution_adjusted_pnl` and `execution_expected_pnl` stay distinct: the
former uses `otherAmountThreshold` (or the configured slippage override), the
latter uses `outAmount`. Paper-only observations have no actual confirmed fill:
`confirmed_entry_fill_out_amount` and `confirmed_exit_fill_out_amount` are
explicit nulls, and quote-derived simulation fills are marked
`exit_fill_is_simulated`.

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
- `execution_adjusted_pnl` and `execution_expected_pnl` are simulated
  delayed-quote outcomes; they are not proof a transaction would have landed.
  Confirmed fills require actual execution, so paper observation keeps
  `confirmed_entry_fill_out_amount` / `confirmed_exit_fill_out_amount` null.

### Exit model

- `quoted_pnl` reuses the primary `_quote_exit` row (an actual Jupiter sell
  quote for the primary paper entry amount at the paper close time) instead
  of issuing a duplicate sell request. The row records
  `quoted_exit_reused_primary_quote = true` and the primary quote result as
  audit detail; if the primary quote failed or was not Jupiter, the observer
  records that failure rather than substituting another quote.
- `execution_adjusted_pnl` and `execution_expected_pnl` sample a live-style
  exit delay (deterministically from the 16 observed successful horizon exits:
  `[433, 578, 588, 631, 638, 644, 704, 711, 718, 734, 758, 805, 811, 815,
  883, 1021]` ms, mean ≈ 717 ms, median ≈ 714.5 ms) and fetch the sell quotes
  at `exit_ts + sampled_exit_latency_ms`. The v4 stop-loss retry failure is
  excluded from the successful-exit distribution.
- Sell proceeds use the sell quote's slippage threshold for
  `execution_adjusted_pnl` and expected output for `execution_expected_pnl`,
  then subtract modeled exit fees with the same live-style accounting as
  `_record_live_trade`: `entry_cost = notional + entry_fee`,
  `exit_net = exit_value - exit_fee`, `pnl = exit_net - entry_cost`.
- Retries are explicit (`LANE_EXECUTION_MAX_ATTEMPTS`, default 3;
  `LANE_EXECUTION_RETRY_DELAY_MS`, default 500 ms) and every attempt is
  recorded. `LANE_EXECUTION_FAILURE_PROBABILITY` (default 0) models per-attempt
  on-chain failure deterministically. If every exit attempt fails, the row
  conservatively books the position as unsold (`exit_value_sol = 0`) with all
  incurred fees paid.
- With `LANE_EXECUTION_FAILURE_PROBABILITY=0` (the deployed validation
  configuration), results must be labeled **execution-aware, without modeled
  on-chain failures** (`model.result_scope = execution_aware_without_modeled_onchain_failures`
  and the same `result_scope` in `summary.json`). They must not be interpreted
  as including live on-chain failure behavior.

## Quote traffic isolation and priority

- Primary entry, round-trip and exit quote paths are unchanged and are marked
  as active (`_run_primary_quote`). Observer-only requests never route through
  the primary provider configuration changes: they use a dedicated concurrency
  semaphore (`LANE_EXECUTION_MAX_CONCURRENT_QUOTES`, default 1), a per-trade
  request budget (`LANE_EXECUTION_QUOTE_BUDGET_PER_TRADE`, default 9 covering
  the delayed entry quote plus delayed conservative/expected exit quotes), and
  defer for at most `LANE_EXECUTION_MAX_PRIMARY_DEFER_MS` (default 2000 ms)
  while a primary quote operation is active.
- Waiting behind *another observer request* is a separate policy from
  primary-quote deferral: the observer semaphore queue uses its own timeout
  (`LANE_EXECUTION_OBSERVER_QUEUE_TIMEOUT_S`, 0 derives `quote_timeout_s + 2`,
  the longest a slot-holding observer request can run), so a queued observer
  is not cut off merely because the primary-defer interval elapsed. After
  acquiring a slot the observer re-checks primary activity before sending.
  `queue_wait_ms` is recorded per attempt so observer-queue waiting is never
  conflated with Jupiter request latency.
- Each observer quote attempt passes `single_slippage_bps` (the execution
  slippage override, else `quote_slippage_bps`) and `max_attempts=1` to
  `JupiterQuoteProvider`. One observer attempt is therefore one HTTP request:
  retries do not fan out across the provider's slippage ladder or its internal
  retry loop. The provider's default ladder/retry path for primary quotes is
  untouched.
- The primary `_quote_exit` result supplies `quoted_pnl`, so the observer does
  not re-request the same sell quote. Budget-exhausted/deferred/concurrency
  skips are recorded explicitly in the attempt audit with null PnL and a
  status; they are never treated as fills.

## Persistence and resume

- `execution.jsonl` is append-only and durably appended; deduplication is by
  `(mint, entry_ts)`.
- Pending entry and close observations are persisted in `state.json`
  (`execution_entries`, `execution_pending`, plus observer quote budget counts
  in `execution_quote_requests`) while the flag is enabled. On
  restart `load_state` restores them and `run` resumes pending observations.
  A pending entry or exit observation whose target time already passed while
  the process was down is recorded with an explicit
  `entry_observation_unavailable_after_restart` or
  `exit_observation_unavailable_after_restart` status, null PnL, and
  `unavailable_at_ms`; no post-restart quote is substituted for missed history.
  Only future targets resume. Rows already appended are never duplicated.
- `summary.json` carries an `execution_aware` aggregate. Coverage uses all
  primary closed trades as the denominator and distinguishes `primary_closed`
  (alias `closed`), `completed_observations` (alias `observed_closed`),
  `pending_observations`, `missing_observations`,
  `observation_coverage_pct`, `quoted_closed`, `execution_closed`,
  `execution_expected_closed`, `quoted_coverage_pct`, `execution_coverage_pct`,
  `execution_expected_coverage_pct`, sums of the PnL fields,
  `incomplete_trades`, `incomplete_primary_closed`, unresolved pending entry
  counts, status counts (including `execution_expected_skipped_statuses`, so an
  expected-output failure stays visible when the conservative path succeeded),
  `failure_modeling_enabled` and `result_scope`. A pending close therefore
  lowers coverage instead of inflating it. Use coverage and status counts
  together with aggregate PnL; missing observations are not silent zero fills.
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
   `quoted_pnl - mark_pnl`, `execution_adjusted_pnl - mark_pnl` and
   `execution_expected_pnl - mark_pnl`, plus failure/retry, budget/deferral
   and restart-skip statuses and execution coverage, per closed trade and in
   aggregate. Use medians and quantiles alongside means; quote-only marks can
   be stale and tail-driven. Never report aggregate execution PnL without its
   `execution_coverage_pct` / `incomplete_trades` context. Label a
   failure-probability-0 run **execution-aware, without modeled on-chain
   failures**; do not present its delayed-quote PnL as proof of landing.
4. Until a separate pre-registration, this is measurement only: no live
   restart, no live-rule edit, no change to frozen presets from this sample.
