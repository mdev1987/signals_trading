# Docs index

The project readme is [`../README.md`](../README.md). This page only routes
the 45+ documents in this directory, because most of them are the audit trail
of strategies that were rejected — they are kept on purpose, not maintained.

## Start here

| doc | what it is |
|---|---|
| [`RESEARCH_STATUS.md`](RESEARCH_STATUS.md) | one-paragraph current status |
| [`STREAM_MIGRATE_LANE.md`](STREAM_MIGRATE_LANE.md) | the deployed lane's changelog and readings, v4 → v8 |
| [`../DEPLOY.md`](../DEPLOY.md) | operating a host that already has the project |
| [`VPS_MIGRATION.md`](VPS_MIGRATION.md) | moving to a new VPS, with the post-move checklist |
| [`BACKUPS.md`](BACKUPS.md) | nightly run-directory tarballs, retention, restore, off-host copy |

## The current sample (v8)

| doc | what it is |
|---|---|
| [`V8_FIRST_PRINT_PREREGISTRATION.md`](V8_FIRST_PRINT_PREREGISTRATION.md) | frozen contract: the 0.5 SOL first-print gate, the 300 checkpoint, the falsification rule |
| [`V8_FIRST_PRINT_ADDENDUM.md`](V8_FIRST_PRINT_ADDENDUM.md) | the gate is regime-dependent by construction; recent-regime evidence |
| [`V8_CHECKPOINT_300.md`](V8_CHECKPOINT_300.md) | what 300 closed trades can decide, and what is forbidden at that point |
| [`V8_DIRECTENTRY_CHECKPOINT_300.md`](V8_DIRECTENTRY_CHECKPOINT_300.md) | the 0.2 SOL directentry variant at its 300-close checkpoint (passed; lane continues) |
| [`PRINTCAP_PREREGISTRATION.md`](PRINTCAP_PREREGISTRATION.md) | first-print cap variant; frozen 2026-12-16 at 15 closes after archive replay did not support it |
| [`NOCAP_PREREGISTRATION.md`](NOCAP_PREREGISTRATION.md) | active replacement: cap off, everything else inherited; new run directory |
| [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md) | the 30-trade live execution test (0.1 SOL, `max_open 1`), not started |

## Why the earlier versions stopped

| doc | verdict |
|---|---|
| [`V7_PARTIAL_EXIT_PREREGISTRATION.md`](V7_PARTIAL_EXIT_PREREGISTRATION.md) | 50/50 exit failed all three held-out criteria |
| [`V6_ENTRY_DEADLINE_PREREGISTRATION.md`](V6_ENTRY_DEADLINE_PREREGISTRATION.md) | 150 ms entry fix worked; stopped at 63 trades by decision, no verdict |
| [`V5_PUMPAMM_PREREGISTRATION.md`](V5_PUMPAMM_PREREGISTRATION.md) | frozen, never retuned |
| [`EXIT_HORIZON_UPSIDE.md`](EXIT_HORIZON_UPSIDE.md) | longer horizons cannot fix the losers (superseded by the v7 result) |

## Execution, cost and live readiness

- [`LIVE_READINESS_REVIEW.md`](LIVE_READINESS_REVIEW.md) — gap register G1–G10 and
  the adapter status (G3/G5 still partial).
- [`CANARY_PREREGISTRATION.md`](CANARY_PREREGISTRATION.md) — the **v4** canary,
  never started, not revived by the v8 canary.
- [`EXECUTION_COST.md`](EXECUTION_COST.md), [`EXECUTION_RESEARCH.md`](EXECUTION_RESEARCH.md),
  [`EXECUTION_FEE_AUDIT.md`](EXECUTION_FEE_AUDIT.md), [`POOL_FEE_MEASUREMENT.md`](POOL_FEE_MEASUREMENT.md)
  — what a round trip really costs, and why 1.25 %/side is a model.
- [`QUOTE_PNL.md`](QUOTE_PNL.md) — shadow quote PnL recorded on every exit
  quote row: the mark-vs-executable gap.
- [`EXECUTION_AWARE_PAPER.md`](EXECUTION_AWARE_PAPER.md) — additive paper-only
  observer: `mark_pnl`, `quoted_pnl`, `execution_adjusted_pnl` and
  `execution_expected_pnl` side by side with live-style latency, fees,
  slippage, optional failures/retries and isolated quote traffic.
- [`FIRSTQUOTE_PREREGISTRATION.md`](FIRSTQUOTE_PREREGISTRATION.md) — the
  first-attempt retry cohort bar, evaluated with [`COHORT_LAB.md`](COHORT_LAB.md).
- [`CAPACITY_CURVE.md`](CAPACITY_CURVE.md) — impact vs size from the recorded
  pump-amm reserves.

## Retired lanes and research tools

These describe work that is no longer run. They are the evidence for the
decisions above, not instructions:

`SCANNER_EVIDENCE.md`, `TP50_VARIANT.md`, `QUOTE_GUARD_*.md`, `ENTRY_*.md`,
`ENTRY_EXITABILITY_*.md`, `EXIT_POLICY_STUDY.md`, `MIGRATE_EXIT_STUDY.md`,
`FIRST_PROBE_RESULT.md`, `ESTABLISHED_FEASIBILITY.md`, `DEV_LABELS.md`,
`EARLY_FLOW_STUDY.md`, `LOSING_TOKEN_REVIEW.md`, `COMPOUND_STUDY.md`,
`AVE_HOT_MONEY_STRATEGY.md`, `DEBOT_SNAPSHOTS.md`, `STRATEGY_REPORT.md`,
`CHANGELOG.md`, `new_strategy/`.

## Tool readmes

`README_ave_signals.md`, `README_backtest_dataset.md`,
`README_execution_simulator.md`, `README_multi_day_backtest.md`,
`README_shard_filtered_replay.md` document individual research scripts in
`src/`, including the point-in-time dataset builder
([`README_DATASET_BUILDER.md`](README_DATASET_BUILDER.md), formerly this
directory's `README.md`).

[`SHRINE_STAGE1_DATA_QUALITY.md`](SHRINE_STAGE1_DATA_QUALITY.md) is the Stage 1
Shrine archive coverage and data-quality audit, including the Stage 2 adapter
gates and go/no-go recommendation.

`scanner_evidence_summary.csv` is a generated table for `SCANNER_EVIDENCE.md`.
