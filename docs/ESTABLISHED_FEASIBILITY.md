# Established-token feasibility — short-horizon momentum

Status: **report-only feasibility study, 2026-12-02. Result: kill.** No bot
code, gate, threshold or live behaviour is changed. This is not a
pre-registration and nothing here is a tradeable result.

## Question

The fresh-launch scanner was retired because its catastrophic tail is a
15 s cliff and its gross edge is ~0. The next candidate segment is
**established Solana tokens**, where a collapse to dust is structurally rarer.
This study asks the cheapest possible version of that question:

> On liquid, established Solana pools, does a simple PIT momentum,
> mean-reversion or breakout signal on 5-minute bars earn more than a
> realistic round trip over a 5–120 minute hold?

The sample is deliberately **favorable**: current liquid survivors. If the
edge is absent here, the segment change alone does not fix the strategy.

## Rule declared before looking

A variant is viable only if, at the base cost:

1. it has at least **200 trades**, and
2. the **pool-cluster bootstrap 95 % CI lower bound of the mean net return
   is above zero**.

Everything else is exploratory, regardless of how good a single cell looks.
This rule is applied per variant × horizon.

## Data and PIT construction

- Source: GeckoTerminal public API, 5-minute USD OHLCV.
- Universe: 18 curated established Solana pools (age ≥ 12 days, pool
  liquidity ≥ $100k), one pool per token. Appendix lists them.
- Bars: 34,527 total, up to ~7 days of contiguous 5-minute bars per pool;
  pools with long gaps were kept but any trade whose feature window or hold
  window spans a gap was excluded.
- Signal at bar `t` close: `mom3 = close[t]/close[t-3]-1`,
  `mom12 = close[t]/close[t-12]-1`, volume z-score over the prior 20 bars,
  20-bar SMA and 20-bar high.
- Entry at bar `t+1` **open**; exit at bar `t+H` **close**. No look-ahead.
- Non-overlapping: after an entry, the next entry in that pool waits `H+1`
  bars.
- Costs: base **0.70 %/side** (1.40 % round trip). Sensitivity: 0.50 %/side
  (1.00 % round trip) and the 0.40 %/side explicit-fee floor.

Variants: baseline (every bar), 15-minute momentum at +1 %/+2 %/+5 % with
volume z ≥ 1, 60-minute momentum at +2 %/+5 %, 15-minute mean-reversion at
−2 %/−5 %, a 20-bar high breakout with volume z ≥ 2, and a trend filter
(close > SMA20 and 60-minute momentum > 0).

## Result

Only **baseline** and **trend** reach 200 trades at any horizon. Both are
negative at every horizon; the momentum and breakout variants never reach the
sample floor.

Net mean return at 0.70 %/side:

| variant | n (5 m) | 5 m | 15 m | 30 m | 60 m | 120 m |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| baseline | 5,165 | −1.384 % | −1.370 % | −1.345 % | −1.335 % | −1.296 % |
| trend | 2,557 | −1.409 % | −1.399 % | −1.389 % | −1.362 % | −1.262 % |
| mom3 +1 % (n < 200) | 122 | −1.352 % | −1.223 % | −1.124 % | −1.031 % | −0.571 % |
| mom12 +2 % (n < 200) | 84 | −1.207 % | −1.128 % | −1.003 % | −0.620 % | −0.145 % |
| breakout (n < 200) | 83 | −1.455 % | −1.376 % | −1.188 % | −1.031 % | −0.861 % |

The baseline's **gross** mean is +0.006 % to +0.096 %: the market was flat
over the sample, so the net is essentially the cost model. The best gross
among the adequately sampled variants is trend at 120 m, **+0.130 %** — an
order of magnitude below the 1.40 % round trip.

The rare high-threshold cells do show positive gross, but they are tiny and
their cluster CIs include negative:

| cell | n | gross | net @0.70 %/side | CI95 net |
| --- | ---: | ---: | ---: | ---: |
| mom3 +2 %, 30 m | 14 | +1.86 % | +0.44 % | [−1.74 %, +1.67 %] |
| mom3 +2 %, 120 m | 11 | +2.34 % | +0.92 % | [−0.98 %, +2.53 %] |
| mom12 +5 %, 30 m | 7 | +2.21 % | +0.79 % | [−2.73 %, +2.04 %] |

These are 7–14 trades. They are not a strategy, and picking them after seeing
the table is exactly the data dredging the declared rule is meant to prevent.

## Cost sensitivity

The gross means are cost-independent, so the arithmetic is direct:

- Best **adequately sampled** gross: trend at 120 m, +0.130 %. At 1.00 %
  round trip it is ≈ −0.87 %; even at the 0.80 % explicit-fee floor it is
  ≈ −0.67 %.
- Best under-sampled momentum gross: mom3 +1 % at 120 m, +0.831 %. At 1.00 %
  round trip it is ≈ −0.17 %; at the 0.80 % fee floor it is ≈ +0.03 %, with
  n = 61 and a CI that includes negative.

There is no realistic cost case in which an adequately sampled variant is
positive.

## Conclusion

**Kill.** Moving from fresh launches to established tokens does not create a
short-horizon edge. The adequately sampled signals earn less than 0.15 % gross
over 5–120 minutes, while the cheapest realistic round trip is 0.8–1.4 %.
The segment change removes the cliff but also removes the volatility that
could pay for the costs; it does not produce alpha.

This closes the "same 5-minute playbook, safer tokens" idea. It does **not**
prove that no established-token strategy can work — only that simple
momentum/mean-reversion/breakout on 5-minute bars does not.

## Caveats

- **Survivorship bias is upward.** The universe is today's liquid pools. If
  anything, the true result is worse.
- **One regime, ~7 days.** No claim about other market conditions.
- **5-minute bars.** No queue, latency or intra-bar path; entry is the next
  bar's open, which is optimistic.
- **18 pools, gaps.** Some pools trade sparsely; gap-spanning trades were
  excluded, so the effective sample is smaller than 34,527 bars suggests.
- **Multiple testing.** 10 variants × 5 horizons. The declared rule and the
  200-trade floor control it, but the rare high-threshold cells are
  exploratory.
- **Costs.** 0.70 %/side base, 0.50 %/side low, 0.40 %/side explicit-fee
  floor. Real slippage on a 0.1 SOL order in a $1M pool is small, but the
  explicit fee is not.

## What would change the answer

Only a signal with a **gross** edge above ~1.5 % per trade, or a materially
longer horizon where the gross move can exceed the round trip. Both need a
new dataset and a new pre-registration; neither is a filter on this one.

## Appendix — universe

| symbol | pool | liq (USD) | vol 24h (USD) |
| --- | --- | ---: | ---: |
| JUP | `C1MgLojNLWBKADvu9BHdtgzz1oZX4dZ5zGdGcgvvW8Wz` | 0.50 M | 1.02 M |
| RAY | `2AXXcN6oN9bBT5owwmTH53C7QHUXvhLeu718Kqt8rvY2` | 1.43 M | 2.10 M |
| JTO | `G2FiE1yn9N9ZJx5e1E2LxxMnHvb1H3hCuHLPfKJ98smA` | 0.66 M | 0.09 M |
| PYTH | `9n3dSLrERZQp95dHXywft7xV8D8xnGFLaUHtEhQVaXaC` | 0.29 M | 0.18 M |
| BONK | `31p1hptjhFo6ZD8oBqkfutNXQKGGPyi7YcEAfsyKW777` | 0.23 M | 2.38 M |
| WIF | `EP2ib6dYdEeqD8MfE2ezHCxX3kP3K2eLKkirfPm5eyMx` | 3.98 M | 0.17 M |
| JitoSOL | `BoeMUkCLHchTD31HdXsbDExuZZfcUppSLpYtV3LZTH6U` | 0.78 M | 1.95 M |
| MNDE | `ByXmPDEzK68zV2werup4fhhhUPwXDWD1PWBqkXEdbQyi` | 0.34 M | 0.00 M |
| W | `4gBdoceUxqqcyzgAqkN3wC5FivB34FwFJvTvgdUf6vLz` | 0.10 M | 0.00 M |
| POPCAT | `FRhB8L7Y9Qq41qZXYLtC2nw8An1RJfLLxRF2x9RwLLMo` | 2.34 M | 0.10 M |
| FARTCOIN | `Bzc9NZfMqkXR6fz1DBph7BDf9BroyEf6pnzESP7v5iiw` | 4.79 M | 0.20 M |
| TRUMP | `3C5YE97HADPDxZehYq9Cis8AXr9aNyrUsczKzE1nDbW9` | 3.72 M | 9.43 M |
| PENGU | `2866MvCKPGz9LdnPcmPueoV3mA2Ac1ceEQ8Xqb9VNefu` | 0.24 M | 0.19 M |
| RENDER | `FZ8MJvdTPbp8juhtFCCzb7LsKunhexgzShGQ59SUJkNL` | 0.29 M | 0.07 M |
| HNT | `91axdGmMoqQQg2MPUXKxT3bdqX4p2RMLXqZSQgXn2JpM` | 0.22 M | 0.05 M |
| KMNO | `3ndjN1nJVUKGrJBc1hhVpER6kWTZKHdyDrPyCJyX3CXK` | 1.43 M | 1.17 M |
| JLP | `6NUiVmsNjsi4AfsMsEiaezsaV9N4N1ZrD4jEnuWNRvyb` | 0.48 M | 3.27 M |
| BOME | `DSUvc5qf5LJHHV5e2tD184ixotSnCnwj7i4jJa4Xsrmt` | 9.97 M | 0.49 M |
