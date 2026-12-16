# v8-firstquote — do not chase a mint the router cannot quote at the print

Status: **pre-registered 2026-12-14; evaluation starts at the parent lane's
restart onto the recording build, 2026-12-14 14:18 UTC. Read on the 100th
retry, 2026-12-16 02:31 UTC: `shelve` (§7); the gate is not adopted.** Paper
only. The variant is **not** a second process (the feed allows one WebSocket) and **not**
a new run directory: it is the parent's complementary cohort, defined below.
Never pooled with the frozen `stream_migrate_v8_firstprint05_20261211`, v9, v4,
TP50, Stage A or the archive. `LIVE_TRADING_ENABLED` stays `0`.

It changes **one** rule against directentry. The entry-impact fallback, the
impact ceiling, the price-gap guard, the 0.2 SOL stake, `max_open`, the 30 s
exit and the fee are inherited unchanged, so a difference between the two
cohorts is attributable to this rule alone.

## 1. Why

In the first 189 closes of directentry, the cleanest split is not the impact
field, it is whether the **first buy quote was ready** at the print
(`docs/DIRECTENTRY_PREREGISTRATION.md`, correction section):

| entry | n | PnL | mean/trade | net winners | PF |
| --- | ---: | ---: | ---: | ---: | ---: |
| first quote ok | 132 | +1.917 | +0.0146 | 67.2 % | 2.54 |
| needed a `quote_not_ready` retry | 57 | −0.300 | −0.0053 | 8.8 % | 0.48 |

Every failed first attempt was `quote_not_ready` ("inputMint or outputMint is
not a valid token mint"): Jupiter has not indexed the freshly migrated mint.
The retry succeeds ~650 ms later and the lane books the entry at the original
print. Those entries have no 30 s move (median gross +0.4 % vs +8.7 %), so
after the round trip they lose, and the loss is not two outliers: without the
two +71 % winners the cohort is −0.57 SOL.

This is development evidence, not an edge claim, and it is confounded:

* **55 of the 57 retries are also fallback trades**, so "no first quote" and
  "admitted without a real aggregator route" cannot be separated in that
  sample. The fallback/guarded split carries no signal once conditioned on the
  retry flag (t ≈ −0.6).
* The frozen 0.1 sample is the only clean look at unindexed mints that still
  passed the v3 guard: **4 traded, all 4 won** (+0.103 SOL). n=4 cannot
  outweigh 57, but the gate would remove a population that was profitable
  there.
* The effect is on the 30 s path, not on the fill: the retry quote's pool spot
  is a median −0.18 % from the print, so paper is not materially optimistic.

So the hypothesis is **not** "unindexed mints are bad". It is: *if the router
cannot quote the mint at the print, the trade that the print implies is not
available, and chasing the route 650 ms later buys a flat path.* That is
testable forward, and that is all this sample does.

## 2. The change

```
--entry-quote-not-ready-retries 0
```

* `quote_not_ready` on the **first** entry quote attempt is **terminal**: the
  candidate is skipped and recorded as `entry_quote_not_ready` instead of being
  retried inside the 5 s window.
* Nothing else changes. A non-`quote_not_ready` order error, a timeout, a guard
  rejection and a missing round-trip quote behave exactly as in directentry.
* Paper and live share the rule. The live path has the same retry loop, so a
  live variant would behave the same way — this is not a paper-only overlay.

Inherited, unchanged: `--entry-impact-fallback`, `--max-entry-price-impact-pct
25`, `--max-entry-price-gap 3`, `--notional-sol 0.2`, `--max-open 10`,
`--horizon-s 30`, `--fee 0.0125`, `--entry-deadline-ms 150`,
`--entry-window-ms 5000`, `--min-first-print-sol 0.5`, the guards and the
recording.

The flag is implemented with its own tests: `--entry-quote-not-ready-retries`,
part of the strategy fingerprint, exposed as
`LANE_ENTRY_QUOTE_NOT_READY_RETRIES` (default 8, the v8 loop). Setting it to 0
is the variant. The rule lands in the code before the window opens; the parent
keeps the default 8 through the restart.

## 3. How it is evaluated (no second process)

The feed permits **one** WebSocket per key. A second lane was started on
2026-12-14 and disconnected in a loop: `1008 policy violation ... please keep
only one websocket connection`. The parent was not disturbed, but the second
process never saw a migration, so it was stopped. The variant is **not**
deployed as a lane, and no second sample directory exists.

It does not need one. The rule only *removes* candidates, and everything that
could make a removed trade change a kept trade is fixed: the signal, guards,
size (a flat 0.2 SOL, not a fraction of balance), `max_open`, fee and 30 s
mark are identical, and peak concurrency is 3 of 10. So the retained trades'
prices, sizes and capacity are unaffected by the skip, and the variant's
realised sample **is** the parent's first-attempt cohort.

| item | value |
| --- | --- |
| parent run dir | `output/paper/stream_migrate_v8_directentry_20261213` |
| variant sample | parent rows with `entry_quote_attempts == 1` in the window |
| counterfactual skipped | parent rows with `entry_quote_attempts >= 2` in the window |
| mode | paper, `LIVE_TRADING_ENABLED=0` |
| window anchor | the parent's restart onto the recording build, 2026-12-14 14:18 UTC |

Rows written before the anchor have no `entry_quote_attempts` and are excluded:
they are the development sample that motivated the rule, not evidence.

**Recording.** Trade rows carry `entry_quote_attempts` (1 = first quote ok,
≥2 = retried) on both the paper and live builders. Recording only: it is not a
guard and does not change a fingerprint. Without it the cohort would have to be
re-derived from `quotes.jsonl` on `(mint, entry_ts)`, which is fragile.

## 4. Bar and decision rule

Window: **until the parent has 100 retry closes with `entry_ts` after the
anchor, capped at 4 days** (expected ~1.6 days at the current rate: ~210
closes/day, ~30 % retried).

Primary endpoint — the **counterfactual**, not the variant's own PnL: the
parent's retry cohort inside the window.

| outcome | decision |
| --- | --- |
| mean PnL/trade ≤ −0.002 SOL **and** the 90 % bootstrap CI is entirely below 0 | **adopt** the gate and queue it for the next live variant |
| CI includes 0, or mean ≥ 0 | **shelve**; the gate is a coincidence of the first sample |

Secondary sanity checks, reported not decisive: variant PF and mean vs the
parent's whole window; variant max drawdown; the variant's own tail (top-5
contribution); and the two +71 %-type winners the gate gave up.

The decision is recorded even if the answer is "shelve". The sample is frozen
at the bar, not extended, and never retuned mid-window. Any change to the rule
is a new pre-registration.

**Window-rate contingency (fixed 2026-12-14, before any post-anchor retry
close).** The 100-retry bar assumes the ~30 % retry rate of the development
sample. The first eight post-anchor closes were all first-attempt
(`entry_quote_attempts = 1`), which at a 30 % rate has probability ≈ 6 %. If the
rate stays low the bar will not be reached inside four days, so the response is
fixed in advance:

* count retry closes with `entry_ts` at or after the anchor, daily;
* at the 4-day cap, read the primary endpoint on the retries that exist, report
  the 90 % bootstrap CI at that `n`, and record **`inconclusive`** if the CI
  spans 0 — a shortfall is not a decision;
* never widen the rule, pool samples, extend on a hunch, or substitute the
  variant's own PnL for the counterfactual.

A low retry rate can only change whether the bar is read at full power, never
the bar itself.

## 5. What would falsify it

* Retry closes forward make money (mean ≥ 0), i.e. the first sample's −0.300 is
  a late-sample artifact.
* The apparent effect is carried by a couple of rugs: if the retry cohort's
  forward mean is positive once its worst 3 trades are removed, the gate is
  tail-trimming, not filtering.
* The gate removes a disproportionate share of the big winners (the frozen
  sample's 4-for-4), so the variant's own PF drops below directentry's.

## 6. Explicitly not changed

Impact source (still `aggregator`; `price` remains a live-only pre-registration
decision), the fallback, size, max-open, exit horizon, stops (closed: v9 fixed
stop and ratchet both rejected), fees, Telegram, the canary fingerprint, the
frozen samples, and `LIVE_TRADING_ENABLED`.

## 7. Result — 2026-12-16 02:31 UTC: **shelve**

The window closed on the 100th post-anchor retry, `entry_ts`
**2026-12-16 02:31:40 UTC** (anchor 2026-12-14 14:18 UTC). The sample is frozen
at the bar; it is not extended.

| side | n | PnL SOL | mean | median | 90 % CI mean | PF | net win |
| --- | ---: | ---: | ---: | ---: | --- | ---: | ---: |
| first attempt (kept) | 236 | +2.3177 | +0.00982 | +0.00879 | [+0.00494, +0.01526] | 2.16 | 69.1 % |
| retry (counterfactual) | 100 | −0.4153 | −0.00415 | −0.00414 | **[−0.00953, +0.00253]** | 0.58 | 22.0 % |

The primary endpoint is the retried cohort. The point estimate clears the bar
(mean −0.00415 ≤ −0.002 SOL/trade) and the direction is exactly as the
hypothesis predicted — 100 retries, PF 0.58, 22 % winners — but the **90 %
bootstrap CI is not entirely below zero** (upper end +0.00253).

**Verdict: `shelve`.** The gate is not adopted and is **not queued for live**.
The rule is `adopt` only when the mean is ≤ −0.002 SOL *and* the whole 90 % CI
is below 0; a CI that includes 0, or a non-negative mean, is `shelve` (§4). The
parent lane continues unchanged with `--entry-quote-not-ready-retries 8`, no
second sample is created, and the retry cohort is never pooled or retuned. A
different rule is a new pre-registration.

Recorded for the trail: the point estimate stayed negative and stable for most
of the window (mean ≈ −0.003 to −0.004 throughout), so the shelve is a power
result, not a contradiction — 100 retries with a per-trade sd this wide cannot
exclude zero. The gate did give up real winners (the retry cohort's top-5 is
+0.4919 SOL), which is the tail-trimming risk flagged in §5. The executable
read is unchanged by this result.

## Appendix — hypotheses examined on the same data and **not** registered

* **Rich-migration gate** (`liquidity_sol ≥ 70` or `mcap_sol ≥ 450` → skip).
  Improves the in-sample number in both samples (frozen +0.993 → +1.070;
  directentry +1.632 → +1.983), but it is a post-hoc tail trim: the 70–71 SOL /
  437–450 mcap band contains both +12 % winners and a −65 % mark, the cut
  sensitivity is non-monotone (the gain disappears as the cut moves to 90/600),
  and the mechanism is unproven. Not a variant.
* **Impact/fallback variants.** No signal once conditioned on the retry flag
  (t ≈ −0.6); within first-attempt-only entries the fallback half is better.
* **Longer horizon, fixed stop, ratchet.** Already closed out of sample
  (`docs/EXIT_HORIZON_UPSIDE.md`, `docs/V9_PREREGISTRATION.md`,
  `docs/V9_RATCHET_PREREGISTRATION.md`). Not reopened.
