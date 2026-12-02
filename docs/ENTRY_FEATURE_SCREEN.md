# Entry-feature screen — does anything predict the catastrophic tail?

Status: **report-only, hypothesis-generating, 2026-12-02.** No gate, threshold,
sizing or bot behaviour is changed. Samples are never pooled. This note records
a negative result so it is not re-run as if it were new.

## Question

The scanner's catastrophic tail is not visible at the first quote probe (V2:
0.991× vs 1.001×) and not visible in the Debot per-token snapshot (liquidity,
holders and market cap are identical). This screen asks the remaining question:
**is there any entry-time feature in the scanner's own card/history payload
that separates the catastrophic trades, and does it hold in a second sample?**

## Rule declared before looking

A feature is a candidate only if **all** of the following hold:

1. AUC separates catastrophic from other in the **same direction** in both
   samples (`AUC >= 0.55` or `<= 0.45` in both).
2. The top-vs-bottom quintile catastrophic rate differs by **at least 10
   percentage points** in both samples.
3. The quintile trend is monotone (at least 3 of 4 steps in the same
   direction) in both samples.

A feature that passes in one sample but reverses in the other is noise, not a
candidate. With ~21 features and a null AUC standard error of ~0.03 (V2) and
~0.035 (Stage A), a single-sample AUC of 0.58 is only ~2.5 SE from 0.5 and is
not evidence on its own.

## Samples

| sample | lane | closed | catastrophic | note |
| --- | --- | ---: | ---: | --- |
| V2 (discovery) | `scanner_pumpfun_amm_tp50_quote_guard` | 659 | 150 (22.8 %) | 0.50× / 15 s guard rescues some collapses |
| Stage A (confirmation) | `scanner_pumpfun_amm_entry_exitability_v1` shadow | 322 | 101 (31.4 %) | no guard; raw 5-min outcome |

The outcome definitions differ by design: V2's guard can exit a collapsing
position near 0.50×, so its catastrophic rate undercounts the raw risk. The
two samples are reported separately and are **not pooled**. A real entry
separator should still point the same way in both.

## Result

| feature | V2 AUC | V2 q5−q1 | Stage A AUC | Stage A q5−q1 | verdict |
| --- | ---: | ---: | ---: | ---: | --- |
| `hist_sells_5m` | 0.488 | −4.0 pp | 0.586 | +35.9 pp | **flips** |
| `hist_pre_vol_30m_sol` | 0.453 | −6.3 pp | 0.612 | +18.8 pp | **flips** |
| `hist_flow_1m_sol` | 0.452 | −7.0 pp | 0.552 | +12.5 pp | **flips** |
| `liquidity_usd` | 0.507 | +1.4 pp | 0.419 | −11.3 pp | **flips** |
| `hist_age_min` | 0.499 | −3.2 pp | 0.577 | +20.3 pp | flat in V2 |
| `hist_pre_volume_sol` | 0.453 | −6.3 pp | 0.612 | +18.8 pp | **flips** |
| `hist_buys_5m` | 0.479 | −4.8 pp | 0.532 | +6.2 pp | flat |
| `hist_trades_5m` | 0.477 | −4.8 pp | 0.534 | +7.8 pp | flat |
| `hist_signers_5m` | 0.476 | −4.8 pp | 0.529 | +4.7 pp | flat |
| `hist_pre_trades` | 0.477 | −4.8 pp | 0.534 | +7.8 pp | flat |
| `hist_pre_signers` | 0.476 | −4.8 pp | 0.529 | +4.7 pp | flat |
| `hist_dd_from_high` | 0.485 | +2.1 pp | 0.427 | −17.2 pp | **flips** |
| `hist_pre_ret` | 0.499 | −1.7 pp | 0.509 | +7.8 pp | flat |
| `mcap_usd` / `mc_usd` | 0.526 | +5.9 pp | 0.578 | +29.0 pp | same way, **unusable** |
| `delivery_lag_ms` | 0.483 | −1.7 pp | 0.508 | −2.1 pp | flat |
| `entry_delay_ms` | 0.502 | −0.2 pp | 0.496 | −3.7 pp | flat |
| `entry_impact` | 0.500 | +0.6 pp | 0.500 | +10.5 pp | flat |
| `entry_quote_price_impact_pct` | 0.500 | +4.4 pp | 0.528 | +11.8 pp | flat |
| `entry_quote_slippage_bps` | 0.500 | +0.6 pp | 0.500 | +10.5 pp | flat (constant 50) |
| `entry_reference_deviation_pct` | 0.537 | +5.2 pp | 0.567 | +10.4 pp | same way, **degenerate** |

**Candidates under the declared rule: 0.**

## What the near-misses are

- **`hist_sells_5m` / `hist_pre_vol_30m_sol` / `hist_flow_1m_sol`** are the
  strongest Stage A features (AUC 0.586–0.612) and all say "more pre-entry
  activity → more catastrophic". That is counterintuitive, and all three
  reverse in V2 (0.488, 0.453, 0.452). They are sample-specific, not a signal.
- **`mcap_usd`** points the same way in both samples (higher market cap →
  slightly more catastrophic), but it is **0 for 468/659 V2 rows (71 %) and
  204/322 Stage A rows (63 %)**. The AUC is driven by the minority with a
  populated field; it cannot be a universal filter.
- **`entry_reference_deviation_pct`** is the only continuous feature that
  points the same way in both samples. It is also **degenerate**: its values
  cluster at −0.86 and +0.416/+0.417/+0.448, so the quintiles mostly split
  ties. The AUC is 0.537 / 0.567 and the trend is not monotone. It is a
  quote-timing artifact, not a token property.
- **`entry_delay_ms` and `delivery_lag_ms`** are flat in both samples. Faster
  delivery does not help.

## Conclusion

There is **no stable entry-time separator** in the scanner's available card
and history features. Combined with the earlier results — Stage A 0/322 dust,
Debot liquidity/holders/mcap identical, first probe 0.991× vs 1.001× — the
fresh-launch card signal is exhausted for entry filtering. Adding another
filter to this signal would be data dredging, not a new hypothesis.

## Consequence for the next pre-registration

The next honest test must change the **signal source or market segment**, not
add a filter to `scanner_pumpfun_amm`. In particular:

- another fresh-launch Telegram channel has the same structural cliff and is
  unlikely to fix the tail by itself;
- an on-chain new-pool trigger is the same market segment;
- a signal on **established** tokens (where a 15 s collapse to dust is
  structurally rarer) is a different hypothesis and needs its own data and
  pre-registration. The short-horizon version of that hypothesis was tested on
  2026-12-02 and killed; see `docs/ESTABLISHED_FEASIBILITY.md`.

Any candidate from this note is hypothesis-generating only. Nothing here is a
result to trade.
