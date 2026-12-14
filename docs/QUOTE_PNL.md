# Shadow quote PnL — what the paper lane would have returned at the quotes

Status: **recording since 2026-12-14 (commit on `main` before any row existed).**
Recording only: it never moves the booked paper PnL and is not part of the
strategy fingerprint.

## 1. The gap it measures

Paper v8 books the entry at the feed print and the exit at the last print at
+30 s (`trade_return`). It also applies a flat 1.25 %/side fee and **no**
price impact. The real order would be filled by the aggregator route:

- declared on each trade already: `entry_out_amount` came from the entry quote
  at the stake;
- the exit quote is fetched right after the close by `_quote_exit`, at the
  tokens that entry quote returned, and is written to `quotes.jsonl`.

So the two quotes together price the **round trip** with both AMM fees and both
impacts inside it. That number was never recorded next to the mark PnL; every
comparison had to be rebuilt offline and the cohort join was brittle.

## 2. What is recorded

On every `kind == "exit"` row of `quotes.jsonl`:

| field | meaning |
| --- | --- |
| `quote_return` | `out_amount / (notional_sol × 1e9) − 1`; both fees and impacts included |
| `quote_pnl_sol` | `quote_return × notional_sol` |
| `notional_sol` | the stake the entry quote was taken at (0.2) |
| `entry_out_amount` | tokens the entry quote returned |
| `mark_return` | `return_pct` booked on the trade row (gross, capped at +999 %) |
| `mark_pnl_sol` | `pnl_sol` booked on the trade row (net of the flat fee) |

The mark fields are written on the row even when the quote fails (`ok: false`),
so a missing quote is visible rather than inferred. `quote_return` is `null`
when there is no `out_amount`.

The helper is `quote_return()` in `src/stream_migrate_lane.py`. Nothing is
subtracted from the quote a second time: the AMM fee (1.2 %/side) is already in
`out_amount`.

## 3. Measured on 2026-12-14, before this recording existed

215 closes of `output/paper/stream_migrate_v8_directentry_20261213`, joined by
`(mint, entry_ts)`:

| statistic | value |
| --- | --- |
| quote lag `quoted_at − exit_ts` | p10 28 ms, p50 121 ms, p90 214 ms |
| quote − mark, **median** | **−0.010 return** = **−0.0020 SOL/trade** (−1.0 % of notional) |
| quote − mark, mean | +0.156 return = +0.031 SOL/trade |
| trades where the paper mark overstates | 65 / 215 (30 %) |
| quote mean | +0.214 return/trade (contaminated, see below) |

**Read the median, not the mean.** The mean is dominated by a handful of
trades where the exit mark is up to the 60 s freshness limit stale while the
quote is live 120 ms after the deadline; on a token that has kept moving, a
stale mark can be off by +100–190 % of return. That is a property of the mark,
not of the quote: inside the same rows the aggregator exit route prices within
0.32 % (mean absolute) of the AMM-exact quote from the pool reserves.

The median says the flat 1.25 %/side model is close to the executable route at
the typical trade, and the paper mark is optimistic by about **1 point of
return**, roughly a third of the +3.1 %/trade mean edge. That is the number to
watch as the sample grows; the mean of the two estimators is not comparable
until the exit-mark staleness is studied on its own (a separate
pre-registration, not this recording).

## 4. What it is not

- Not a fill. It is the aggregator quote for the exit tokens 120 ms after the
  deadline; slippage, priority fees and failed sends are still outside it. The
  fill-vs-quote residual is the live canary's job.
- Not the paper PnL. Reports must keep both; a report that silently swaps one
  for the other is wrong.
- Not on the trade row on purpose: the exit quote is fetched after the trade is
  booked (fire-and-forget, so a slow quote never delays a close) and
  `trades.jsonl` is append-only.

## 5. Reproduce

```python
import json
t = [json.loads(l) for l in open(f"{run}/trades.jsonl") if l.strip()]
q = [json.loads(l) for l in open(f"{run}/quotes.jsonl") if l.strip()]
ext = {(r["mint"], int(r["entry_ts"])): r
       for r in q if r["kind"] == "exit" and r.get("ok")}
gaps = [ext[(r["mint"], int(r["entry_ts"]))]["quote_pnl_sol"] - r["pnl_sol"]
        for r in t
        if (r["mint"], int(r["entry_ts"])) in ext]
```

After this commit the join is direct: `quote_pnl_sol − mark_pnl_sol` on the exit
row itself.
