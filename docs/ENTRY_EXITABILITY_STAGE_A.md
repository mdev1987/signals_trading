# Entry-exitability Stage A — shadow quote capture

Source of truth: `ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt` and the Stage A
review brief. This document covers **Stage A only**. Stage B (the gated
control/treatment paper books) remains blocked until the Stage A dataset and
report are complete and reviewed.

Status: **implemented and run; closed early 2026-12-02.** The lane ran as the
sole app from 2026-11-30 22:23 UTC to 2026-12-02 03:56 UTC and was stopped at
322 observations over 3 UTC days (target 500 / 5 days). See "Result" below.

## What Stage A answers

At the moment the bot would actually enter, can the full intended position be
bought and then sold back through Jupiter, and how often is the sell side
already dust, unavailable, invalid, or stale?

It is measurement infrastructure. It does **not** veto entries, reserve
capital, change fills/exits, or alter PnL.

## Frozen values

| setting | value |
| --- | --- |
| experiment id | `scanner_pumpfun_amm_entry_exitability_v1_stage_a` |
| data version | `1` |
| dust threshold | `0.01` (1 % of the buy-side input) |
| quote-pair freshness | `3000 ms` (exactly 3000 accepted) |
| sell quote input | exact raw token output of the buy quote |
| ratio numerator | sell quote SOL/WSOL output in lamports |
| ratio denominator | buy quote SOL/WSOL input in lamports |
| failure policy | record, never block the strategy |

Fees are **not** subtracted again: the aggregator quote output already
reflects route-level fees and price impact. The decision is integer-safe
(`sell_out * 100 <= buy_in * 1` for the 1 % threshold).

## Safety invariants

- `enqueue` only writes a small append-only `started` record and does a
  bounded `put_nowait`; it never awaits a quote. The `started` write is
  flushed but not `fsync`ed, so it survives a process/container restart without
  putting a disk-sync stall in the entry path. Completed observations are
  `fsync`ed off the entry path.
- Quote work runs in a bounded worker pool (default concurrency 2, queue 256,
  per-quote timeout 8 s).
- A capture failure is logged and recorded; it cannot raise into the entry
  path.
- Records live in `<run-dir>/entry_exitability_shadow/stage_a.jsonl`, separate
  from the strategy's trading-state database. Keep that directory stable for
  the life of one capture; it is not part of the trading fingerprint because
  it cannot change a trade.
- No signing, transaction construction, or broadcasting is reachable.
- The frozen lanes only get a shadow when `--entry-exitability-mode shadow` is
  set **and** the lane's rule is
  `scanner_pumpfun_amm_entry_exitability_v1`. Every other lane is untouched.

## Running it

The current live process must not be disturbed. Stage A needs a lane that
receives the scanner cards. Two supported options:

### Option 1 — a dedicated Stage A run (recommended after the current run ends)

```bash
env PYTHONPATH=src .venv/bin/python -m paper_bot live \
  --rule scanner_pumpfun_amm_entry_exitability_v1 \
  --entry-exitability-mode shadow \
  --fee 0.0125 \
  --notional-sol 0.1 \
  --entry-delay-ms 5000 \
  --max-entry-delay-ms 60000
```

This lane runs the frozen scanner entry/exit policy and records shadow
candidates. It takes its own paper trades, but those are **not** part of the
Stage A quote analysis.

### Option 2 — add the experiment lane to the existing process on its next
planned restart

```bash
env PYTHONPATH=src .venv/bin/python -m paper_bot live \
  --rule scanner_pumpfun_amm_tp50_quote_guard \
  --ab-rule scanner_pumpfun_amm_entry_exitability_v1 \
  --entry-exitability-mode shadow \
  --fee 0.0125 --notional-sol 0.1 \
  --tp-pct 0.5 --quote-guard-ratio 0.5 --quote-guard-interval-ms 15000
```

The guard lane keeps its rule and parameters; only the experiment lane captures
shadow quotes. A/B runs do not support paper-state resume, so use this only at
a planned restart.

Do **not** start a second live process that logs in to the same Telegram
session while the current one is running.

### Mode switch

`--entry-exitability-mode`:

- `off` (default) — nothing changes.
- `shadow` — Stage A capture; never rejects.
- `gate` — Stage B treatment. **Refused at startup** until the Stage A dataset
  and report are complete and reviewed. The engine code path exists and is
  tested, but the CLI/config validation refuses it on purpose so Stage B cannot
  be started by accident.

The mode is part of the run/recovery fingerprint. `shadow` is rejected unless
the run includes the pre-registered experiment rule.

## Capture record

One JSONL file, append-only. Record types:

| type | when | purpose |
| --- | --- | --- |
| `started` | at the entry decision, before any quote | makes the observation durable; recovery marks unmatched starts `incomplete` |
| `observation` | after the buy + exact-size sell quote pair | the measurement |
| `outcome` | when the real lane decides | joins `actual_entry_taken` / `actual_entry_reason` by `observation_id` |
| `incomplete` | restart/shutdown/queue/timeout | never a zero-value exit |

Key `observation` fields:

- identity/timing: `experiment_id`, `data_version`, `observation_id`,
  `candidate_id`, `rule`, `mint`, `attempt`, `signal_timestamp`,
  `decision_timestamp`, `buy_quote_timestamp`, `sell_quote_timestamp`,
  `captured_at`
- latency: `buy_quote_latency_ms`, `sell_quote_latency_ms`,
  `pair_elapsed_ms`
- amounts: `buy_input_amount` (lamports), `buy_expected_output` (raw token
  units), `sell_input_amount` (exact raw token units), `sell_expected_output`
  (lamports), `sell_min_output_amount`, `quote_asset`, `buy_output_decimals`
- provenance: `buy_route`, `sell_route`, `buy_slippage_bps`,
  `sell_slippage_bps`, `buy_price_impact_pct`, `sell_price_impact_pct`,
  `buy_raw`, `sell_raw` (sanitized)
- decision: `buy_status`, `sell_status`, `buy_error`, `sell_error`,
  `gate_classification`, `exitability_ratio`,
  `exitability_ratio_conservative`, `would_reject`
- context: `liquidity_usd`, `mcap_usd`, `token_age_s`

`buy_status`/`sell_status` describe quote *acquisition*: `valid`, `no_route`,
`unavailable`, `invalid`, or `null` (when the side was never attempted). A
timeout is `unavailable`, never dust. Pair freshness is a gate verdict, so a
pair with two usable quotes can still be `REJECT_STALE`; the report counts those
separately (`paired_with_stale_verdict`) instead of treating them as missing
data.

The scanner card does not carry token age, so `token_age_s` is currently
`null`; the report labels that bucket `unavailable` instead of guessing it.

## Report

```bash
env PYTHONPATH=src .venv/bin/python src/entry_exitability_shadow_report.py \
  --run-dir output/paper/live_YYYYMMDD_HHMMSS \
  --md /tmp/opencode/stage_a_report.md \
  --json /tmp/opencode/stage_a_report.json
```

Or point it directly at the file with `--records path/to/stage_a.jsonl`.

It reports:

- counts (started / observations / distinct candidates / paired valid /
  incomplete / outcomes) and UTC days
- coverage: paired/started, paired/observations, buy-valid, sell-valid
- every failure category and provider error reason, separately
- buy/sell/pair latency (median, p95, p99, max)
- gate classification against both all observations and valid pairs
- exitability ratio: expected and conservative (min, p10, p25, median, p75,
  p90, max), dust count and share against both denominators
- selection effect: would-reject candidates that the real lane still entered
- ratio by liquidity bucket, market-cap bucket, UTC hour, quote-pair latency,
  and token age
- a target status: `INCOMPLETE`, `INCONCLUSIVE`, or `READY_FOR_REVIEW`

Illustrative shape (synthetic, not a result):

```
# Entry-exitability Stage A report

**Status:** `INCOMPLETE`

- Candidate observations: 2 (target 500)
- Paired valid-quote coverage: 100.00% (target 95.00%)
- UTC days: 1 (target 5)
```

## Result (early stop, 2026-12-02)

| metric | value |
| --- | ---: |
| started / observation / outcome | 322 / 322 / 322 |
| incomplete | 0 |
| paired valid-quote coverage | 100.00 % |
| PASS | 322 (100 %) |
| `would_reject` | 0 |
| exitability ratio median / min | 0.9917 / 0.9074 |
| dust (`<= 0.01`) | 0 |
| UTC days | 3 |

The report status is `INCOMPLETE` (322/500 observations, 3/5 days). This is a
declared **early stop**, not a completed Stage A and not a gate pass. The
question is answered: entry-time exitability does not separate the eventual
catastrophes, so Stage B would reject nothing.

The lane's frozen trades closed at **-1.154 SOL** (322 trades, 68.0 % win rate,
catastrophic 31.4 %, write-offs 0.93 %, integrity `VALID`). The strategy was
retired on the separate V2 exit-path replay: the sample is approximately flat
before the 1.25 %/side cost model, and 94 % of catastrophic collapses complete
inside one 15 s quote interval, so no reactive exit can catch them. Archive:
`output/paper/stage_a_entry_exitability_final_20261202/` on the VPS.

## Stage A exit criteria

| requirement | target |
| --- | --- |
| candidate observations | >= 500 |
| valid paired-quote coverage | >= 95 % |
| capture window | >= 5 UTC days |
| complete timestamps on valid pairs | 100 % |
| classifier consistency | 100 % (pure classifier is reused, not reimplemented) |
| existing lane decisions / PnL | unchanged (pinned by
  `test_shadow_does_not_change_entry_or_balance`) |
| secrets in records | zero |

The report is `READY_FOR_REVIEW` only when the count, coverage, and day targets
are met. If most failures are `unavailable`/`stale` rather than genuine dust or
no-route, the study is `INCONCLUSIVE`: fix measurement coverage; do not read the
failures as prevented losses.

## Tests

```bash
env PYTHONPATH=src .venv/bin/python -m pytest \
  src/tests/test_entry_exitability_shadow.py \
  src/tests/test_entry_exitability.py -q
```

Covers the integer boundary (exactly 1 % is dust, 1.000…1 % passes), the
3,000/3,001 ms freshness boundary, failure mapping (no-route vs unavailable vs
invalid), exact buy-output reuse, non-blocking enqueue, timeout classification,
bounded concurrency, dedup, restart recovery, trade-decision isolation, and the
report aggregation.
