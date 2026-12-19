# Execution fee + tail audit of the running TP50/quote-guard lane

Status: **measurement only, read-only.** Nothing here changes the deployed
`scanner_pumpfun_amm_tp50_quote_guard` lane, any gate, any threshold, the cost
model, or any frozen verdict. No parameter is retuned. The 1.25 %/side broker
overlay is **not** changed by this document; it is characterised and left alone.

Sample: `output/paper/live_20261128_011337`, 314 closed trades, snapshot
2026-11-29 07:49 UTC (lifetime PnL **−0.359289 SOL**, equity 9.640711).

## Question

The lane is gross-positive and fee-negative. Two separate claims need testing
before any lever is pulled:

1. Is the deployed 1.25 %/side broker fee a **measurement** or a **buffer**?
2. Are the TP-confirmation failures a **plumbing bug** (router, slippage cap,
   size) or genuinely unsellable positions?

## 1. Where the 1.25 %/side comes from, and what it is not

`docs/EXECUTION_RESEARCH.md` §2.1 already separates the components:

| component | status |
| --- | --- |
| platform fee (`feeBps` = 10) | measured, **inside `outAmount`** |
| pool fee + price impact | measured, **inside `outAmount`** |
| broker `--fee` 1.25 %/side | **assumed**, applied on top of every fill |
| slippage tolerance (50 bps/side) | not applied by paper |
| priority / Jito / signature | not modeled |

So the pool fee is **already in the fill price**. The 1.25 %/side overlay is a
buffer for the things the quote cannot show: slippage beyond the quote, priority
fees, ATA rent.

That distinction matters because the feed shows the pump-amm pool fee is *not* a
constant 0.3 % — it is frequently 1.25 %/side, which is where the overlay number
came from:

`poolFeeRate` on 2026-11-20 12:00 UTC, 3,157 unique pump-amm pools (modal rate
per pool), 560,412 events:

| modal `poolFeeRate` | pools |
| ---: | ---: |
| 1.25 % | 1,387 |
| 0.30 % | 878 |
| 1.20 % | 240 |
| 0.55 % | 158 |
| other (48 distinct values, 0.05 %–3.25 %) | 494 |

**Consequence:** for the modal pool the quote already charges 1.25 %/side, and
the broker then charges another 1.25 %/side on top. The overlay is therefore a
conservative double-cover, not a model of the pool fee. That is defensible for a
paper lane, but it means the reported PnL is a *lower bound* whose distance from
reality is exactly the unmeasured slippage/priority cost.

## 2. How much the overlay is worth

`src/execution_cost_report.py` reprices the 308 trades that had an executable
full-size exit, holding quote prices fixed and varying only the overlay:

| fee / side | slip 0.00 % | slip 0.50 % | slip 1.00 % |
| ---: | ---: | ---: | ---: |
| 0.00 % | +1.031 | +0.718 | +0.405 |
| 0.25 % | +0.875 | +0.561 | +0.248 |
| 0.50 % | +0.718 | +0.405 | +0.092 |
| 0.75 % | +0.561 | +0.248 | −0.065 |
| 1.00 % | +0.405 | +0.092 | −0.221 |
| **1.25 % (deployed)** | **+0.248** | −0.065 | −0.378 |
| 1.50 % | +0.092 | −0.221 | −0.535 |
| 2.00 % | −0.222 | −0.535 | −0.848 |

Sensitivity: **0.1566 SOL per 0.25 %/side**, i.e. ~1.6 % of the account per
quarter-point of overlay.

Break-even, stated on both populations:

| population | break-even all-in overlay |
| --- | ---: |
| 308 trades with an exit route | ≈ **1.65 %/side** |
| lane as traded (all 314) | ≈ **0.68 %/side** (0 % slip) |
| lane, fee = slippage = s | s ≈ **0.35 %/side each** |

The deployed assumption is 1.25 %/side. The unmeasured extras (slippage beyond
quote + priority) are plausibly below that, but the 50 bps/side slippage
tolerance alone sits close to the diagonal break-even. **The sign of this lane is
decided by a number nobody has measured.** That is the whole finding.

The overlay can err in **either** direction, and that must not be forgotten:
it double-covers the pool fee (too high), but paper fills at the quote's
`outAmount` with a ~6 ms quote-to-fill gap, whereas a live fill lands 1–3 s
later on a token that can move several percent in that window (too low). The
two errors are not obviously in the same direction, which is the second reason
not to substitute an opinion for a measurement.

## 3. Where the loss actually sits

| bucket | n | PnL (SOL) |
| --- | ---: | ---: |
| wins | 246 | +6.4006 |
| `near_zero_exit` | 59 | −5.9539 |
| `no_route` | 6 | −0.6075 |
| `forced_no_quote` | 1 | −0.1012 |
| `quote_guard_exit` | 1 | −0.0971 |
| `forced_shutdown` | 1 | +0.0165 |
| **total** | 314 | **−0.3593** |

Average win **+0.0260**, average loss **−0.0994** → break-even win rate 79.3 %,
actual 78.3 %. One point short.

The 308 trades that had an exit route are **+0.2482 SOL already net of the full
1.25 %/side overlay**, and that subset still contains all 59 near-zero wipeouts.
The six `no_route` trades alone cost **−0.6075 SOL**, more than the entire net
loss.

**This is diagnostic, not an estimate of what the lane earns.** Dropping the
worst six trades and calling the rest profitable is the survivorship error this
project already rejected in `docs/SCANNER_EVIDENCE.md`. The correct reading is
narrower and still useful: *fees are not what kills the lane; a handful of
positions that never had an exit route are.* No cost assumption can fix a
position that never quoted; only an earlier probe can, which is precisely what
`docs/ENTRY2S_LANE.md` (L1, first probe at +2 s) pre-registers.

## 4. TP confirmation is not broken

35 trades reached at least one TP confirmation. 42 probe results were recorded:

| status | n | reason |
| --- | ---: | --- |
| `confirmed` | 26 | net ratio ≥ 1.00× entry cost |
| `unconfirmed` | 9 | quote returned, net ratio < 1.00× |
| `unavailable` | 6 | `quote_bad_request` (HTTP 400, dead route) |
| `unavailable` | 1 | `quote_rate_limited` (HTTP 429) |

Of the 9 `unconfirmed` quotes, **8 returned ≤ 3.4 % of entry cost** (ratios
1e-8 to 0.034, price impact −98 % to −100 %): the pool was empty and Jupiter
correctly quoted a token dust amount. Only one is a real near-miss:

- ratio **0.971**, price impact −1.20 %, a sane quote at 2.04e-07 SOL/token.
  It was triggered by a **corrupt mark of 60.002 SOL/token**. The confirmation
  used the *quote*, not the mark, refused the 2.9 % loss, and the position later
  died `no_route`. This is the confirm rule working exactly as designed.

So there is **no router, slippage-cap or sizing bug to fix.** 74 % of TP checks
confirm; the rest are genuinely unsellable, plus one corrupt mark that the rule
correctly rejected. Lowering the confirm ratio below 1.00 would book the 0.971
case as a small loss on a fake +50 % mark — a change that looks like more trades
and is strictly worse.

## 5. Rate limiting is real but did not cost a trade

Quote-guard probes: 5,279 total — 4,819 `ok`, 360 `partial_unavailable`,
100 `unavailable`. Reasons: **429 `quote_bad_request`**, **31
`quote_rate_limited`** (0.59 %).

All 31 rate-limited probes are concentrated in two `no_route` positions that each
made **64 probes in 300 s** (~4.7 s cadence despite `--quote-guard-interval-ms
15000`, because failed quotes retry on the next print) while the pool was already
dead. Their final error is `quote_bad_request`, so no trade was lost to a 429.

Residual risk, not a PnL loss: a dead position can monopolise the quote budget and
push a 429 onto a *different*, still-alive position's confirmation. Worth
watching; **not** worth changing mid-sample, since it alters probe behaviour and
would need its own pre-registration.

## 6. Read-only calibration with `src/fee_probe.py`

`--quote-only` builds a real Jupiter order for both legs and spends nothing.
Three targets, 0.1 SOL, 50 bps tolerance:

| target | router | declared fee | entry / exit impact | round trip |
| --- | --- | ---: | --- | ---: |
| USDC | `jupiterz` | 2 bps | 0.00 % / 0.02 % | **+2.0 bps** |
| pump-amm pool, matured | `metis` | 10 bps | 0.50 % / −1.31 % | **−81.8 bps** |
| lane entries already dead | — | — | −100 % / −100 % | −9,998 bps |

The dead rows are the control: the probe reads the pool, it does not invent a
price.

**`feeBps` is route-dependent, not a constant.** Per Jupiter's docs the
top-level `feeBps` is the *total* charged rate and `platformFee.feeBps` is
Jupiter's own share; the two diverge when gasless support is being recouped.
`src/cost_audit.py` keeps `total_fee_bps` and `platform_fee_bps` as separate
fields and uses the total in quote-embedded cost; summing them would
double-count, while using only the platform share understates the charge on a
gasless-recoup route.
Measured: USDC on `jupiterz` declares **2 bps**, while all 319 of the lane's
pump-amm quotes on `metis` declare **10 bps** (`feeBps` and
`platformFee.feeBps` both 10). So the 20 bps round-trip platform component in
`docs/EXECUTION_RESEARCH.md` is real for this lane, and an early reading of the
USDC number as "no fee is charged" was wrong — it was a cheaper route.

The −81.8 bps pump-amm row is the **optimistic** end: that pool survived and
deepened, while `docs/EXECUTION_RESEARCH.md` measured a 233 bps median
quote-embedded round trip at entry on the fresh pools the lane actually buys.
Either way, the 250 bps overlay sits **on top of** that cost and is comparable
to or larger than the entire measured term.

### Gasless quotes are not measurements

Jupiter can make a swap gasless by three paths: automatic sponsorship for a
taker holding under 0.01 SOL, an RFQ (`jupiterz`) market maker paying
signature and priority fees, or an integrator `payer`. The reliable test is
`signatureFeePayer != taker`. A gasless leg paid no signature or priority fee,
so the gap it shows is not a cost the lane would ever pay.

The lane is immune in practice: paper `/order` quotes are requested without a
`taker`, so no signed gasless transaction can be produced and the probe's
sponsorship test cannot match a recorded paper quote. The frozen sample's
compact quote rows do not persist `taker`, `gasless` or the raw fee fields
(they carry `ok`, amounts, `price_impact_pct`, `router`, `slippage_bps` and
latency), so that claim is structural rather than a field read from
`quotes.jsonl`; recording the raw fee/sponsorship fields is deferred to a new
sample. The probe is not immune, because `--execute` must send a taker.
`src/fee_probe.py` therefore records `fee_bps`, `platform_fee_bps`, `router`,
`taker` and `signature_fee_payer` per leg, flags a gasless leg, and refuses to
compare one against the deployed overlay. It also books the wallet totals
(`totalInputAmount` / `totalOutputAmount`) and leaves a missing executed amount
unmeasured instead of falling back to the quote or reporting a one-leg sum.

`--quote-only` still cannot see fill-vs-quote, which is the one term left
unmeasured; `--execute` measures it and is a human-run action.

## Verdict

- **Do not retune 1.25 %/side.** The grid shows what it is worth, and the
  project rule stands: do not tune the cost constant to flatter PnL.
- **The highest-value next step is still one small funded round trip** to measure
  the real all-in cost. It is the only number that decides whether this lane is
  +0.4 SOL or −0.4 SOL per 314 trades, and it cannot be obtained in paper.
- **The tail, not the fee, is the second lever**, and it is already
  pre-registered as L1 (+2 s first probe). Its frozen order requires the fee
  measurement first.
- **TP confirmation needs no change.** Leave it.
- **No lane change, no gate change, no threshold change is justified by this
  audit.** It removes two candidate levers and confirms the one that remains.

## Limitations

- One lane, one venue, one 1.4-day sample, 314 trades.
- The cost grid holds quote prices fixed; it reprices cost, not the price path.
- `poolFeeRate` is read from one replay hour (2026-11-20 12:00 UTC) and one pool
  type; it establishes that 1.25 %/side is common, not what this lane's pools
  charged.
- Paper fills are at the quote's `outAmount`; a real fill can be worse, which is
  exactly the unmeasured term.
- No executed on-chain transaction exists in this sample, so priority fees, Jito
  tips and ATA rent are absent by construction.
