# Cohort lab — evaluating a rule change without a second lane

The feed permits **one WebSocket per API key**: a second lane is disconnected
with `1008 policy violation ... keep only one websocket connection`. A
candidate rule therefore cannot be A/B-tested by running two variants side by
side. It is evaluated as a **cohort** of the forward sample instead — the
trades the rule would have kept vs the trades it would have skipped — using
fields the lane already records, with no extra process and no re-run.

```bash
env PYTHONPATH=src .venv/bin/python src/cohort_lab.py \
    --run-dir output/paper/stream_migrate_v8_directentry_20261213 \
    --cohort first_attempt --anchor 2026-12-14T14:18Z --decision
```

Read-only: it opens `trades.jsonl` and prints; it never writes into the run
directory.

## Cohorts

| cohort | kept side |
| --- | --- |
| `all` | every trade in the window |
| `first_attempt` | `entry_quote_attempts == 1` — the v8-firstquote candidate would have taken it |
| `retry` | `entry_quote_attempts >= 2` — the candidate would have skipped it |
| `recorded_attempts` | rows that carry `entry_quote_attempts` at all |
| `impact_fallback` | entry admitted through the direct-AMM fallback |
| `impact_guarded` | entry accepted without the fallback |

A row **without** `entry_quote_attempts` (written before the field existed) is
in neither `first_attempt` nor `retry`. Unrecorded is not a first attempt; the
tool is explicit about that on purpose.

`--anchor` / `--until` filter on `entry_ts` (UTC, `Z` accepted). The firstquote
window uses the anchor `2026-12-14T14:18Z` from
[`FIRSTQUOTE_PREREGISTRATION.md`](FIRSTQUOTE_PREREGISTRATION.md).

## Output

Per cohort, both sides: n, total PnL, mean, median, win rate, profit factor, a
90 % percentile bootstrap CI for the mean (4000 resamples, seed 7), and the
top-5 PnL **in SOL** (not a share, which is meaningless when the total is near
zero or negative). Then an unpaired bootstrap CI for
`mean(kept) − mean(skipped)`.

## The pre-registered bar

`--decision` applies the firstquote contract to the **skipped** side and only
for `--cohort first_attempt`; it refuses to run for any other cohort. The bar:
adopt when the retry cohort's mean is ≤ −0.002 SOL/trade **and** its 90 % CI is
entirely below 0.

- Before 100 retry closes the honest answer is **`not yet`**. Printing a
  verdict off five trades is exactly the mistake the pre-registration exists to
  prevent.
- `--at-cap` is the §4 contingency: at the 4-day cap the bar is read on the
  retries that exist, and a CI that spans 0 is **`inconclusive`** — never
  widened, never pooled.

Without `--decision`, every number is descriptive. Reading ten cohorts and
picking the best-looking one is the multiple-comparison trap; only the cohort
named in the pre-registration is a decision.

## State on 2026-12-14 (anchor + 3.5 h)

| | n | mean SOL | 90 % CI | verdict |
| --- | ---: | ---: | --- | --- |
| kept (first attempt) | 25 | −0.00204 | [−0.01981, +0.01248] | — |
| skipped (retry) | 1 | +0.00518 | [+0.00518, +0.00518] | — |

The window is at **1/100 retries**, so the verdict is **`not yet`**. The first
eight post-anchor closes were all first-attempt against a historical ~30 %
retry rate; if that persists the 100-retry bar will not be reached inside four
days and the pre-registered contingency (read at the cap, possibly
`inconclusive`) applies.

## Tests

`src/tests/test_cohort_lab.py` pins the predicates (unrecorded rows in neither
side), the window filter, bootstrap determinism, the `not yet` threshold, the
cap contingency, and that only the `first_attempt` cohort gets a verdict line.
