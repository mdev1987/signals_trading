# Execution cost spike — v8 forward sample

Status: **measurement only, read-only.** Nothing here signs, broadcasts, changes a
strategy parameter or touches a frozen result. Live trading stays disabled. The
sample is the stopped v8 forward run
(`output/paper/stream_migrate_v8_firstprint05_20261206`, 37 closed trades,
2026-12-11 01:43–14:18 UTC), reported on its own and pooled with nothing.

## 1. Question

The v8 paper lane books a **1.25 %/side** fee overlay, and the development
studies quoted a **1.985 %/side** break-even. Both numbers are assumptions, not
measurements. This spike asks: **what does a 0.1 SOL round trip actually cost,
and is the lane's 1.25 %/side overlay real?**

## 2. Method

Three different measurements, kept separate on purpose:

1. **Gross edge** — feed entry print to feed exit print, before any cost.
2. **Explicit cost** — the pool curve at the recorded pool depth:
   * pool fee **0.30 %/side**, measured from reserve deltas on this cohort
     (`docs/POOL_FEE_MEASUREMENT.md`);
   * Jupiter platform fee **0.10 %/side**, measured inside `outAmount`;
   * price impact for 0.1 SOL on a constant-product pool of depth `Q`:
     buy `0.1/Q`, sell `0.1/(Q+0.1)`.
3. **Fixed costs** — 2 transactions × (2,000 priority + 10,000 Jito tip +
   5,000 signature) lamports, plus 0.00203928 SOL of ATA rent per new token
   account.

Quotes are **not** used as a cost input. They are reported in §5 only to show
why they cannot be.

## 3. Result

Run: 37 trades, all with entry and exit quotes.

| term | value |
| --- | ---: |
| gross edge, mean | **+0.98 %/trade** |
| gross edge, median | +6.66 %/trade |
| gross edge, sum | +0.0361 SOL |
| break-even overlay | **+0.49 %/side** |
| paper `--fee 1.25 %/side` | **−0.0561 SOL** |
| measured explicit cost | **+0.547 %/side**, +1.094 % round trip |
| — pool + platform | +0.40 %/side |
| — 0.1 SOL price impact | +0.148 %/side (pool depth 67.4 SOL p50) |
| fixed priority+tip+network | +0.034 % round trip |
| ATA rent, if not closed | **+2.039 % per position** |
| net at explicit cost, rent reclaimed | **−0.0060 SOL** |
| net at explicit cost, rent locked | **−0.0815 SOL** |
| all-in per side with rent | +1.584 %/side |

Two things fall out.

**The 1.25 %/side overlay is a 2.3× buffer.** The quote already contains the
pool fee, the platform fee and the price impact. For a 0.1 SOL ticket in the
67 SOL pools v8 selects, those sum to ~0.55 %/side, not 1.25 %. Most of the
recorded −0.0561 SOL is therefore the buffer, not a paid cost: at the measured
explicit cost the same 37 trades are **−0.0060 SOL**, essentially flat.

**The forward edge is too thin even at true cost.** The sample breaks even at
**0.49 %/side**; the measured explicit cost is **0.547 %/side**. The gap is
0.006 SOL, i.e. the signal and the fee are the same size. This is not a fee
problem that a smarter route fixes — in this window the gross edge itself is
only ~1 %/trade.

**ATA rent is the largest fixed term.** 0.00203928 SOL is 2.04 % of a 0.1 SOL
ticket. `src/cost_audit.py` already records that "the executor does not close
it, so the rent is locked capital after the trade, not a fee." If it is never
reclaimed, it turns −0.006 SOL into **−0.082 SOL**, more than the entire gross
edge. Rent recovery (close-on-exit or a periodic sweep) is not an optimisation;
it is the difference between a flat design and a losing one.

## 4. What this does and does not settle

* **Settled:** the explicit pool + platform + impact cost of a 0.1 SOL round
  trip is **~1.1 %**, not 2.5 % or 4.1 %. The 1.25 %/side and 1.985 %/side
  figures are buffers/sensitivities, not measured fees.
* **Settled:** priority, Jito tip and signature fees are **negligible**
  (0.034 % round trip).
* **Not settled:** the cost of the **aggregator route and fill latency**. The
  lane's `pump-amm` label describes the signal pool, not the execution venue:
  the entry quotes routed `dflow` 56, `okx` 23, `metis` 2. The reserve-based
  0.55 %/side is the **direct pool floor**; a routed fill can be better or
  worse. The quote's own `price_impact_pct` median was **−1.66 %/side** for the
  trades that entered, which would put the route above the pool floor — but see
  §5 for why that number cannot be trusted.
* **Not settled:** whether an exit closes the account. The paper lane does not
  create accounts, so it cannot observe this. `docs/EXECUTION_COST_SPIKE.md`
  below records the live-adapter path that now handles it.

## 5. Why the quotes are not fills

This is the reason the spike did not use quote-marked PnL:

| diagnostic | value |
| --- | ---: |
| entry quote vs feed print | **−23.9 % p50**, −46.8 % p10 |
| exit quote vs feed print | −1.46 % p50 |
| quote-marked PnL | **+1.2449 SOL** |
| recorded paper PnL | −0.0561 SOL |
| entry quote latency | 180 ms p50 / 249 ms p90 |
| entry quote failures | 26 / 107 (**24.3 %**) |

The entry quote prices the token roughly a quarter below the feed entry print,
and half the time it is 47 % below. A quote-marked PnL of +1.24 SOL against a
recorded −0.056 SOL is not a cost estimate; it means the quote is a *different
moment and often a different route* than the fill. The quotes are fetched at
180–249 ms, already past the 150 ms entry deadline, so they cannot represent
what a live order would get. The 153-trade frozen sample showed the same
direction of error (quote-marked +0.9005 vs feed +1.1530).

The reserve curve is the honest sign-free measurement. The **funded round trip**
(one 0.1 SOL buy and sell on a throwaway key) is the only way to close the
fill-vs-quote term, and it is deliberately out of scope here.

## 6. Decision

| gate | result |
| --- | --- |
| explicit cost < 1.5 %/side | **PASS** (0.55 %) |
| all-in cost < 1.5 %/side, rent not reclaimed | **FAIL** (1.58 %) |
| gross edge > explicit cost | **FAIL** (0.49 % vs 0.55 %) |
| quotes behave like fills | **NO** |

* **Do not start a live canary.** The cost gate is met only if the ATA is
  closed and the route behaves like the pool; neither is measured.
* **Close the token account on exit (or sweep rent) before any forward run.**
  This is the single largest measured fixed cost and the one thing fully in
  our control. The sweep is implemented as `src/reclaim_ata_rent.py`: it reads
  a run's mints, derives each ATA, and — only with `--execute`, which requires
  `SOLANA_PRIVATE_KEY` and `SOLANA_RPC_URL` — sends one `CloseAccount`
  transaction per empty account. The default is a dry run that signs nothing.
  On the 37-trade v8 sample it plans **37 accounts and 0.0755 SOL** of rent.
  `CloseAccount` fails on a non-zero balance, so it cannot sell or move tokens.
  The sweep confirms each close and journals the **actual** fee, gross refund
  and net wallet movement (`--journal PATH`); it is idempotent, so an
  unconfirmed close is safe to retry. The lane can also auto-close after a
  full exit when `--live-reclaim-ata-rent` is set (off by default, and the
  frozen canary pins it off). A partial exit is never closed, and a reclaim
  failure cannot affect the already-booked trade.
* **Measure the route, not the buffer.** On the next paper run, record the
  direct pump-amm quote alongside the aggregator quote and log the fill. The
  question is not "is the fee 1.25 %?" (it is ~0.55 %) but "does dflow/okx
  beat the pool by more than the latency costs?"
* **Cost work alone will not rescue v8.** The forward gross edge is ~1 %/trade.
  Even at the measured 1.1 % round-trip cost the sample is flat, and the
  development-set edge that justified v8 did not reproduce. The next signal
  has to earn more than ~1.1 % gross before execution becomes the question
  again.

## 7. Route measurement on the next paper run

The one thing the stopped sample could not answer is whether the aggregator
route is better or worse than the direct pool, and by how much. The paper lane
now records that comparison **beside** the aggregator quote, without touching
the strategy, the PnL or any decision:

* On every trigger event and every print for a live candidate, the lane keeps
  the latest supported WSOL pool snapshot (`src/execution_simulator.py::
  snapshot_from_event`). No extra request is made; the event is one the lane
  already parses. The map is bounded and dropped when the candidate closes.
* `_quote_entry`, `_quote_roundtrip` and `_quote_exit` now write a `direct`
  block computed with `direct_buy_quote` / `direct_sell_quote` (constant-product
  reserves, the same math the execution simulator uses) and a `route` block
  with `aggregator_edge_pct`. That edge is **positive when the aggregator beats
  the direct pool** (cheaper buy, richer sell).
* The two direct helpers are pinned to `ExecutionSimulator.execute` by tests,
  so a lane measurement cannot drift from the simulator's fill model. The
  `direct` value is never read by the entry guard or the close logic.

`src/execution_cost_spike.py` aggregates the rows into a `routes` block and the
report prints it:

```
route measurement (aggregator vs direct pump-amm)
  buy edge p10/50/90      : ... % / ... % / ... %  (aggregator wins N% of M)
  sell edge p10/50/90     : ...
  direct pool fee p50     : ... %/side
  pool snapshot age p50   : ... ms
```

The `direct` block also carries the snapshot `age_ms`, so a run can separate a
routing advantage from a stale-reserve artifact. Nothing was signed; live
trading remains disabled.

## 8. Reproduce

The run directory is not committed (it lives on the VPS and in `output/`):

```bash
env PYTHONPATH=src .venv/bin/python src/execution_cost_spike.py \
    --run-dir output/paper/stream_migrate_v8_firstprint05_20261206
env PYTHONPATH=src .venv/bin/python src/execution_cost_spike.py \
    --run-dir output/paper/stream_migrate_v8_firstprint05_20261206 --json

# Rent sweep: dry run by default, never signs without --execute.
env PYTHONPATH=src .venv/bin/python src/reclaim_ata_rent.py \
    --run-dir output/paper/stream_migrate_v8_firstprint05_20261206
```

Assumptions (all overridable in `CostConfig`): 0.1 SOL notional, 0.30 %/side
pool fee, 0.10 %/side platform fee, 2,000 priority + 10,000 tip + 5,000
signature lamports, 0.00203928 SOL ATA rent. The sell leg uses the entry pool
depth, so the estimate is a floor when depth falls and a slight overestimate
when it rises.

## 9. Change control

New tool, no strategy edit, no fingerprint change, no live authorisation. The
v8 sample is stopped early and stays unpooled. `src/cost_audit.py` and
`src/execution_cost_report.py` are unchanged; they target the older trade
schema and are not used here.
