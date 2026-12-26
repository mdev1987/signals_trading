# Historical Replay / Delay Optimizer (read-only research)

Strictly read-only historical replay, direct-pool execution simulation and
delay/holding-period optimization for the frozen
`scanner_pumpfun_amm_migrate_liquidity_v1` strategy. This subsystem never
touches the paper lane, production parameters, wallets, signing or live
execution.

## Scope and contract

- **Data**: PumpAPI hourly replay archives, streamed locally from
  `replay_root/YYYY-MM-DD/HH.jsonl.zst` (or downloaded read-only from
  `https://replay.pumpapi.io/YYYY/MM/DD/HH.jsonl.zst` with `--fetch-missing`).
- **Baseline**: the frozen migration strategy reproduced exactly, anchored to
  the **first qualifying BUY print decision point** (never the Migration event):
  migration trigger, WSOL quote, `>= 30 SOL` liquidity, first qualifying BUY
  within a 150 ms deadline / 5 s window, first-print bounds `[0.5, 10)` SOL,
  0.2 SOL position, 30 s fixed-horizon exit, 1.25% per-side baseline fee,
  matching `v9_stop_study` decisions and print-mark PnL.
- **Parity gate**: zero-delay replay is verified against
  `v9_stop_study.replay` on the exact shared rule set (upper first-print cap
  disabled for parity; the frozen 10 SOL cap extension is reported separately).
  Entry/exit/hold/matrix optimization runs **only** if parity passes.
- **Archive schema compatibility**: older PumpAPI replay days expose `price` /
  `marketCapQuote` instead of `priceSol` / `marketCapSol`. Missing canonical
  aliases are filled in memory at replay read time for SOL-quoted events; the
  archive and filtered-cache bytes are left untouched.
- **Execution model**: direct constant-product fills reconstructed from
  archival pool reserves with the project `ExecutionSimulator`/direct quote
  formulas, strict `snapshot.ts < exec_ts` cutoffs, modeled fees and reserve
  impact. These are **modeled fills, not historical Jupiter fills**.
- **Bundle guard**: same-token transaction clustering (default 3 ms window)
  flags suspected Jito bundles; modeled orders are deferred outside suspected
  clusters and never inserted inside one.
- **Splits / selection**: chronological UTC-day train/validation/test
  (timestamp-quantile fallback below 3 days). Selection uses the **validation
  split only** (min closed trades default 20); the test split is never read
  during selection.

## Run

```bash
# Full 5-day local corpus
.venv/bin/python src/historical_optimizer.py \
    --days 2026-11-18 2026-11-19 2026-11-20 2026-11-21 2026-11-22 \
    --hours all --workers 8 \
    --output-root output/historical_optimizer \
    --run-name five_day_2026-11-18_to_2026-11-22

# Optional: download a missing hour (read-only) before running
.venv/bin/python src/historical_optimizer.py \
    --days 2026-11-22 --hours 14-23 --fetch-missing --workers 4
```

Key flags: `--entry-delays-ms`, `--exit-delays-ms`, `--holding-periods-ms`,
`--entry-feed-latency-ms`, `--entry-execution-latency-ms`,
`--exit-feed-latency-ms`, `--exit-execution-latency-ms`,
`--bundle-window-ms`, `--min-selection-trades`, `--train-fraction`,
`--validation-fraction`, `--bootstrap-resamples`, `--bootstrap-seed`,
`--block-bootstrap-block-size`, `--no-checksum`, `--allow-missing-hours`,
`--run-dir`. See `src/historical_research/cli.py`.

```bash
# Recompute metrics, paired bootstraps, reports and manifest from an existing
# run's trades.jsonl without re-reading archives or re-simulating trades.
.venv/bin/python src/historical_optimizer.py \
    --rebuild-report-only \
    --run-dir output/historical_optimizer/five_day_2026-11-18_to_2026-11-22
```

## Staged evaluation

1. `baseline` – frozen print-mark and direct zero-delay (30 s) baselines.
2. `entry_sweep` – entry delay `0..2000 ms` at exit delay 0 (validation pick).
3. `exit_sweep` – exit delay `0..1500 ms` at entry delay 0 (validation pick).
4. `hold_sweep` – holding periods `15/20/30/45/60 s` at zero delays (pick).
5. `combined_matrix` – full entry × exit matrix at the validation-selected
   holding period (frozen 30 s fallback).

Each stage selects on validation mean PnL per closed trade, then validation
total PnL, median return, profit factor, scenario name.

## Statistical comparisons and reconciliation

- Absolute scenario performance reports an iid bootstrap 95% CI for mean PnL
  and a chronological moving-block bootstrap CI (`--block-bootstrap-block-size`,
  default 5 trades) for mean PnL, median return and win rate.
- `common_subset.json/.csv` reports the paired per-trade PnL difference
  `scenario - baseline` on the common closed decision-key intersection, with:
  - better/worse/tied counts that sum to the common trade count (tied means
    exact equal PnL);
  - a paired iid bootstrap and paired moving-block bootstrap 95% CI for mean
    and total delta, plus `P(mean delta > 0)`;
  - a per-split (`train`, `validation`, `test`) paired breakdown.
- `summary.md` reconciles full-sample common delta, full-sample all-closed
  delta, and test-split deltas explicitly; the sweep-table `full common delta`
  is the all-splits intersection and is **not** the test-only delta. Absolute
  mean-PnL CIs answer whether returns differ from zero; paired delta CIs answer
  whether the scenario improves on the zero-delay baseline.
- `--rebuild-report-only --run-dir PATH` recomputes all metrics, paired
  bootstraps, reports and the hash manifest from saved `trades.jsonl` without
  modifying trades or re-running simulation.

## Artifacts (run dir)

`config.json`, `archive_manifest.json`, `filtered_cache_manifest.json`,
`ingest_stats.json`, `candidate_migrations.json`, `migrations.jsonl`,
`normalized_events.jsonl.zst` (+ manifest), `strategy_replay.json`,
`parity.json`, `split_manifest.json`, `scenario_definitions.json`,
`scenario_metrics.json/.csv`, `common_subset.json/.csv`, `breakdowns.csv`,
`equity_curves.csv`, `trades.jsonl`, `rejected_executions.json`,
`adverse_selection_cases.json/.csv`, `optimization.json`, `summary.md`,
`output_manifest.json` (with SHA-256 of every artifact).

## Tests

```bash
.venv/bin/python -m pytest src/tests/test_historical_research.py -q
.venv/bin/ruff check src/historical_research src/historical_optimizer.py src/tests/test_historical_research.py
```

Coverage: ingestion/filtering/missing/corrupt/dedupe/order, bundle guard,
direct-pool accounting and explicit rejections, latency composition without
double counting, v9 parity, validation-only selection, split gating,
paired/moving-block bootstrap and tie reconciliation, report-only rebuild
preserving trades, deterministic end-to-end artifacts, and parity-failure
stage skipping.
