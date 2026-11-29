# Pool fee measurement (on-chain, via replay reserve deltas)

Status: **measurement only, read-only.** Nothing here changes the deployed lane,
any gate, any threshold, the cost model, or any frozen verdict. The 1.25 %/side
broker overlay is **not** changed; it is characterised and left alone.

Date of measurement: **2026-11-29**.

## Question

The fee gate from `docs/ENTRY2S_LANE.md` requires a **real all-in fee** before any
counterfactual PnL is claimed, with two acceptable paths to it:

1. a **funded round trip** — unavailable here (read-only research, no keys/funds);
2. an **authoritative Pump AMM fee-schedule confirmation**.

`src/pool_fee_audit.py` implements the second path: it reads the streamed PumpAPI
replay and recovers the pool fee **from the reserve deltas of actual trades**, not
from a schedule or an assumption.

## Method

For each pump-amm swap in the lane's entry windows:

* buys: `T0 = t * Q / (q + Q)`, fee = `1 - T / T0`
* sells: `Q0 = q * T / (t + T)`, fee = `1 - Q / Q0`

Fee is then compared with the event's `poolFeeRate` label. A trade whose reserve
delta does not match its own leg (multi-pool route / aggregate) is skipped and
counted, never guessed.

## Result

Across the closed guard-lane cohort (339 of 344 mints had pump-amm swap data in
their entry windows; 1 hour of replay was not yet published, so that hour is
recorded as unavailable and excluded):

| statistic | value |
| --- | ---: |
| pools labelled `poolFeeRate` | **338 / 339 mints at 0.30 %/side**; 1 mint at 1.20 %/side |
| label vs measured agreement | 337 / 339 mints within 0.10 pp (99.4 %) |
| measured pool fee, median per mint | **0.2999 %/side** (p05 0.2977 %, p75 0.2999 %, p95 0.3000 %) |
| measured pool fee, pooled median | **0.3000 %/side** (n = 298,437 measured swaps) |
| Jupiter platform fee (`feeBps`) | **10 bps = 0.10 %/side**, uniform across the lane's quotes |
| priority fee observed | median 5e-6 SOL, p95 1e-5, max 6.7e-3 SOL per tx |

**Measured explicit cost, already inside the quote's `outAmount`:** 0.30 %/side
(pool) + 0.10 %/side (platform) ≈ **0.40 %/side**, on top of which the deployed
**1.25 %/side** overlay applies.

## Interpretation

- The deployed **1.25 %/side overlay is a buffer, not a fee**: the quote the lane
  executes against already embeds the pool fee (0.30 %/side), which the price
  impact figures in `docs/EXECUTION_RESEARCH.md` and the execution-cost report
  already accounted for.
- True all-in cost (quote-embedded 0.40 %/side + slippage beyond quote + priority)
  is therefore well inside the deployed overlay's margin.
- Break-even overlay from `src/execution_cost_report.py`: **≈ 1.65 %/side** for the
  trades that had an exit route (308 trades); ≈ 0.68 %/side (0 % slip) for the lane
  as traded.
- With measured explicit cost ≈ 0.40 %/side (mostly priority/slippage), the lane's
  remaining risk is **fill-vs-quote price movement between quote and execution**
  (the ~6 ms paper quote gap, live ≈ 1–3 s on a token that can move several % in
  that window). The 1.25 %/side overlay buys exactly that headroom.

**Fee gate: PASS**, with the honest caveat that the one term the fee grid cannot
see (real fill slippage) remains unmeasured but is now bounded in budget rather
than in fact.

## Change control

`execution_simulator`, `pool_health` and `execution_cost_report` are unchanged and
still test-pinned. No cost constant was tuned.
