# Next stage — redesign brief after v8

Status: **v8 stopped early on 2026-12-11 at 37 of 300 closes, no verdict.**
Live trading remains disabled. This document is a fork, not a new
pre-registration: nothing here is allowed to start a run until one direction is
chosen and written up as its own contract.

## 1. What the evidence actually says

| sample | n | 0 bps | 50 bps/side | +1.985 %/side | note |
| --- | ---: | ---: | ---: | ---: | --- |
| v8 paper, Dec 6–9 | 153 | +1.1530 | — | — | PF 5.09; quote-marked +0.9005 |
| v8 forward, Dec 11 | 37 | −0.0561 | — | — | PF 0.80; stopped early |
| local 10 h, Nov 21 | 54 | +0.2321 | +0.1761 | +0.0947 | +1.75 %/trade at live cost |
| VPS 10 h, Dec 11 | 63 | −0.0117 | −0.0742 | −0.1651 | −2.62 %/trade at live cost |

Reads:

* The entry does have a gross edge in some windows — +3 to +4 %/trade — but it
  is **regime-dependent** and disappears in others. The 153-trade +1.15 SOL
  sample did not reproduce forward.
* The loss is concentrated in the left tail: in the live sample two crash-class
  trades (−67 %, −86 %) cost 4× what the other 35 trades made.
* A one-parameter stop was screened on 117 archive entries and **rejected**:
  it clipped winners and did not improve PnL consistently
  (`docs/V9_PREREGISTRATION.md`).
* Cost is not a detail. The round-trip bar is 2.53 % at 1.25 %/side, **4.05 %**
  at 1.985 %/side, and **~5.1 %** once 50 bps/side slippage is included. The
  good windows clear the first bar and barely clear the last; the bad window
  does not.

So the next design has to change one of three things: **the mean gross move**,
**the left tail without clipping the right tail**, or **the cost per side**.
Re-tuning the existing entry has now failed at all three.

## 2. The bar any redesign must clear

* Pre-registered before the run, one change at a time, new run directory, never
  pooled with v8 or the 153-trade sample.
* At the 300-close checkpoint: PnL > 0, PF ≥ 1.20, `crash60` ≤ 2.5 %, and
  top-5 PnL concentration no worse than v8's.
* Reported at three cost levels: print fills, 50 bps/side, and 1.985 %/side.
  A result that only works at 0 bps does not count.

## 3. The fork

### A. Cost-first execution (recommended first)

Measure what a 0.1 SOL round trip actually costs: direct `pump-amm` execution
instead of the aggregator, priority fee, rent, slippage, failed-transaction
rate. Target **< 1.5 %/side all-in**. This is not a new signal and will not make
a negative-mean signal positive, but it moves the bar from ~5.1 % to ~3 %, which
is the difference between “dead” and “worth testing” for everything else.

Deliverable: one number, p50/p90 per side, over ~100 paper/dry-run round trips.
No signing, no broadcast. Cheapest, fastest, and it gates the rest.

### B. Smart-money flow signal

Replace “first 0.5 SOL buy” with “a wallet with a demonstrated record is
buying”. The CabalSpy integration already exists (`--cabalspy-sample`), and the
toolset exposes labeled wallets, calls, cluster signals and stats. Hypothesis:
informed flow predicts the next few minutes better than the first print.
Requires a new data pipeline, a wallet-selection rule fixed in advance, and its
own forward run. Weeks, not days; genuinely different edge.

### C. Maker / exit-liquidity role

Earn the spread instead of paying it. Hard on `pump-amm` (AMM, no limit
orders); would need a venue with a real book or a different asset. Highest
upside per trade, highest engineering and adverse-selection risk.

### D. Horizon / thesis screen

The existing harness can sweep 15 / 20 / 45 / 60 s immediately. The archive
says 30 s ≈ 60 s with a fatter tail at 60 s; hours are untested and memecoin
drift is unforgiving. Low prior, cheap to check, but it is still the same
signal and the same in-sample days.

### E. Stop

The evidence supports this too: the entry edge is thin against cost, the tail is
structural, and every attempt to fix it has failed. Stopping is a legitimate
outcome, not a failure of effort.

## 4. Recommendation

**A first, then B.** Cost is the binding constraint and the only lever that can
be measured without a new sample. If A reports > 1.5 %/side, the taker
first-print design is not live-viable and B/C must justify themselves on their
own economics. If A reports < 1.5 %/side, B becomes worth a pre-registered
forward run. Do not run D as a rescue; the archive days are in-sample and
already used.

### A result (2026-12-11)

Measured on the 37-trade v8 forward run, `docs/EXECUTION_COST_SPIKE.md`:

| term | value |
| --- | ---: |
| explicit pool + platform + impact | **0.547 %/side** (1.094 % round trip) |
| priority + tip + signature | 0.034 % round trip |
| ATA rent, if not closed | **2.039 % per position** |
| all-in per side with rent | 1.584 % |
| forward gross edge | +0.98 %/trade (break-even 0.49 %/side) |
| paper −0.0561 SOL at explicit cost | −0.0060 SOL (rent reclaimed), −0.0815 (locked) |

So the explicit cost gate **passes** (0.55 % < 1.5 %), but the **all-in** gate
fails once the unclosed ATA rent is counted, and the forward gross edge
(0.49 %/side) is already below the explicit cost (0.55 %/side). Cost is not a
2–4 % wall; it is a ~1.1 % floor that the current signal barely fails to clear.
The 1.25 %/side and 1.985 %/side figures were buffers/sensitivities, not
measured fees.

## 5. Immediate actions

1. v8 is frozen and off: app deleted, `NOTE.md` written, sample unpooled. Done.
2. Cost spike (A) done: explicit 0.55 %/side, all-in 1.58 %/side with locked
   rent, forward gross edge 0.49 %/side. See `docs/EXECUTION_COST_SPIKE.md`.
3. Rent recovery is implemented and hardened: `src/reclaim_ata_rent.py` is
   dry-run by default, confirms each close, and journals the actual fee/refund.
   `--live-reclaim-ata-rent` (off by default, pinned off in the frozen canary)
   closes the empty ATA after a full live exit. On the 37-trade v8 sample the
   plan is 37 accounts / 0.0755 SOL. Nothing was signed; live trading is off.
4. Measure the route, not the buffer: record a direct pump-amm quote beside the
   dflow/okx quote on the next paper run. The unfunded quote data cannot settle
   fill-vs-quote; a funded 0.1 SOL round trip (separate, explicit) is the only
   way to close it.
5. Scope B on paper only: which wallets, which entry trigger, which exit, and
   the kill criteria. Do not start B while the existing signal's gross edge is
   below its measured cost — the next signal has to clear ~1.1 % gross first.

Kill criteria for any new run: at 100 closes, stop if PnL < 0 and
`crash60` > 2.5 %; at 300, apply the bar in §2. No retuning on the forward
sample, ever.
