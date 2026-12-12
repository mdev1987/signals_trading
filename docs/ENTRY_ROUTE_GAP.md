# Where the profit is: entry routing, not exit

Status: **measured 2026-12-12 on the fresh v8 sample. Report-only.** No lane
change, no signing, no key spend. This is the profitability decomposition behind
"fix execution first".

## 1. Question

The fresh sample `stream_migrate_v8_firstprint05_20261211` made **+0.2310 SOL**
over 48 closes at the recorded paper marks (print fills, 1.25 %/side). Where
would that come from under realistic execution, and which lever (entry or exit)
actually carries it?

## 2. Method

`src/entry_route_gap.py` re-prices the same 48 trades from the recorded quotes
(`trades.jsonl` + `quotes.jsonl`) under four routing models, position = 0.1 SOL:

| model | entry fill | exit fill |
| --- | --- | --- |
| paper | print | print (+1.25 %/side) |
| direct | pump-amm reserves | pump-amm reserves |
| aggregator | Jupiter quote | Jupiter quote |
| route | cheapest of the two | best of the two |

Effective quote prices already include pool fee and impact.

## 3. Result

| model | total SOL (48 trades) | mean/trade |
| --- | ---: | ---: |
| paper (print fills) | **+0.2310** | +4.8 % |
| direct / direct | +0.1311 | +2.7 % |
| direct / aggregator | +0.1318 | +2.8 % |
| aggregator / direct | **+1.5734** | +32.8 % |
| aggregator / aggregator | +1.5776 | +32.9 % |

**The entire difference is on the entry, and the exit is irrelevant.** Switching
the exit from direct to the aggregator moves PnL by 0.0007 SOL; switching the
entry moves it by +1.44 SOL.

**Entry gap is systematic, not one quote.** The accepted entry quote prices the
first print at a median **0.800×** the print (32 / 48 trades >10 % cheaper;
extremes to 0.48×). The direct reserve quote is at 1.013× the print, as it
should be. So Jupiter is finding a venue ~20 % cheaper than the pump-amm pool on
nearly all migrations.

That is the migration arbitrage: at graduation the token still has liquidity on
the old pump.fun bonding curve at a price below the new pump-amm pool, and the
aggregator routes the buy there. It is the same thing the tracked smart money
does (~13 s before our print, see `docs/SMART_MONEY_ENTRY_FEASIBILITY.md`).

## 4. The catch — quotes are not fills

A ~20 % systematic entry discount is either free money or a stale/illiquid
route, and the data cannot tell them apart:

* the magnitude is large enough to be arbed instantly by bots if it were freely
  executable at size;
* one **direct** quote is already wrong by 8.76× (`5Rw3ebAx…`), which shows the
  reserve model can misprice a token, so the quote layer is not trustworthy by
  default;
* the lane's gap guard passes these quotes because the ratio stays inside
  [⅓, 3], so "the guard accepted it" is not evidence that it fills.

**The entire profitability question is therefore: does a 0.1 SOL entry actually
fill at the aggregator quote?** Nothing in this report answers that. It is
exactly the blocked measurement in `docs/EXECUTION_COST_SPIKE.md` — a real fill,
or an unsigned simulation (Jupiter `/build` with `dexes`), under the no-signing
rule.

## 5. The verified picture (no aggregator edge)

If the aggregator entry is *not* real, execution is direct and the verified
numbers are:

| | SOL (48 trades) |
| --- | ---: |
| direct round trip, gross | +0.1311 |
| ATA rent if locked (2.039 %/position) | −0.0979 |
| direct, rent reclaimed | **+0.1311** |
| direct, rent locked | **+0.0332** |

So in the conservative case the strategy is **marginal**: +2.7 %/trade gross,
and rent reclaiming alone is worth 75 % of the verified profit. That is still a
real, mechanical lever — `src/reclaim_ata_rent.py` already exists; it just has to
run on every close.

## 6. What to do

1. **Resolve the entry fill before anything else.** It is the difference between
   a marginal strategy (+0.13 SOL) and a good one (+1.57 SOL on 48 trades). One
   real or unsigned-simulated 0.1 SOL entry settles it. Highest-value next
   experiment by a wide margin.
2. **Reclaim rent on every position** — verified, ~0.098 SOL / 48 trades.
3. **Then execution:** buy on the cheapest venue (aggregator if it fills), sell
   direct on pump-amm (exit routing is a wash, so prefer the pool for
   reliability), close ATAs.
4. **Only then size up.** With a confirmed entry edge the constraint moves from
   "is it positive" to "how much can the route absorb"; measure capacity before
   scaling.
5. Do **not** add stops, trailing, or entry filters — all rejected on this data.

## 6a. Instrumentation now in place (2026-12-12)

The lane already fetches the full Jupiter `/order` payload into `FillQuote.raw`
and then discarded it, keeping only `router` and `price_sol`. It now persists a
compact `route_plan` on every entry / roundtrip / exit quote row
(`route_plan_summary` in `src/stream_migrate_lane.py`): one entry per hop with
the venue `label`, the pool `amm` key, the per-hop `in_amount` / `out_amount`
and the `bps` share. This is read-only and changes no price, guard or decision.

That answers the *first half* of the entry question from the next sample: the
`route_plan` shows **which venue** produced the ~0.80× price — if it is
`Pump.fun` (the old bonding curve) or a different pool than `pump-amm`, the
mechanism is confirmed and the remaining question is only capacity.

**Rent reclaim (#2) needs no work:** it is already implemented in both the lane
(`live_reclaim_ata_rent`) and the executor (`CloseResult.rent_sol`), default off
only so the frozen canary cannot change silently. A live variant enables it.

**Resolving the fill itself (forward-only).** The remaining half — does the
route *fill* 0.1 SOL at that price — cannot be answered from history because the
pools move. Two clean options, both forward-only and both no-broadcast:

* **Unsigned simulation.** `/build` with a throwaway `taker` pubkey returns the
  swap instructions and the quote in one response; assemble the v0 transaction
  and submit it to Helius `simulateTransaction` with `sigVerify: false`. Nothing
  is signed or broadcast, and the simulation returns the real `postTokenBalances`,
  i.e. the actual `outAmount`. Run it on the next N entries and compare the
  simulated `outAmount` with the quote's.
* **Tiny funded fill.** One real 0.1 SOL round trip once live execution is
  allowed; end-to-end truth, including latency and the route actually landing.

Until one of those runs, the +1.57 SOL model stays a **quote**, not a result.

## 7. Reproduce

```bash
env PYTHONPATH=src .venv/bin/python src/entry_route_gap.py \
  --run-dir output/paper/stream_migrate_v8_firstprint05_20261211
```

`--json` for the machine-readable block. Caveat is printed with the result: the
numbers are quotes, not fills.