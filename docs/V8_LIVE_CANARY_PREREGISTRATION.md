# v8 live canary — pre-registration

Status: **pre-registered 2026-12-08, amended 2026-12-14 before any fill, never
started, no live trade exists.** This fixes the rules before the first v8 live
trade. Once a live trade exists, none of the numbers below may be edited; a
change is a new pre-registration and a new run directory.

The canary tests the **execution path**, not the edge. It is never pooled with
paper v8, v7, v6, v5, frozen v4, the v4 canary, v3/v2/v1 or the archive study.
The v4 canary in `CANARY_PREREGISTRATION.md` stays inactive and is not revived
by this document.

## 1. Why this exists

Paper v8 books the entry at the feed print and the exit at the last print at
+30 s. Both are **marks, not fills**. The only number that matters for real
money — the difference between the paper PnL and the executed PnL — has never
been measured in this project. A 30-trade canary measures it in about a day,
whereas the edge read needs ~1,184 paper trades (three weeks). The two
questions are independent, so the canary does not wait for the 300-trade
checkpoint.

Worst case, if every one of the 30 trades is a total loss, the cost is
`30 × 0.1 = 3.0 SOL`. That is **not** the expected cost, and it is exactly why
the caps below exist: the daily loss cap stops new entries after 0.15 SOL, and
the stop rules in §5 end the canary early.

## 2. Scope

| item | value |
|---|---|
| rule | v8 exactly (`docs/V8_FIRST_PRINT_PREREGISTRATION.md`) |
| signal | WSOL-quoted pump.fun migration, `quoteInPool >= 30 SOL` |
| venue | `pool == "pump-amm"` only |
| first-print gate | first qualifying BUY print `< 0.5 SOL` → abandon the mint |
| entry | first `buy` within 150 ms, notional `>= 0.01 SOL` |
| entry mode | `prepare → guard → execute` (G1 split) |
| guards | impact ceiling 25 % (inert, §2a), quote/feed price gap 3×, wallet + gas reserve |
| exit | exact raw `entry_out_amount` at entry + 30 s, real sell |
| paper fee overlay | **not applied**; live PnL is executed SOL net of fees |
| sample window | **30 closed live trades or 3 days**, whichever comes first |
| mode | `--mode live --execute`, `LIVE_TRADING_ENABLED=1` |

The signal, gate, guards, horizon and size are unchanged from the frozen v8
pre-registration. The only change is paper → live execution.

## 2a. Amendment 1 — 2026-12-14: the impact guard is the price gap

Made **before any fill**, so the contract is still the pre-first-trade one. The
rule change is one field: `entry_impact_source` goes from `aggregator` to
`price`. `CANARY_V8` pins `price`, and the fingerprint test pins it too. Every
other number in §2 and §3 is unchanged; `max_entry_price_impact_pct` stays
pinned at 25 % but is inert under this source (it is kept so the fingerprint
still states it explicitly).

Why, measured on the 213 closes of
`output/paper/stream_migrate_v8_directentry_20261213`:

| observation | value |
| --- | --- |
| closes where the aggregator `priceImpact` is present at all | **25 / 213** |
| sign of that field when present | **negative on most** (median −1.9 %) |
| entries a 10 %, 15 % or 25 % ceiling would have blocked | **0** |
| rank correlation between that field and the trade's return | **+0.22** |
| AMM-exact impact of the same 0.2 SOL orders (pool reserves) | **0.21 % median, 0.39 % max** |

A guard that fires on 0 of 213 trades and reads a field that is absent on 88 %
of them is not a guard; it is a no-op with a fail-closed branch that would
reject a live entry whenever the provider omits the number. The economically
real check is the one that already exists: the quote price against the feed
print (3×, which did fire 3 times in this sample) plus the 30 SOL liquidity
floor, the 0.1 SOL notional cap, the slippage ladder and `max_open 1`.

Rejected alternative: gating on the **direct AMM** impact. The live path cannot
use it — live executes the aggregator route, and the executor's prepared order
carries no pool-reserve snapshot — so it would be a fail-closed guard built on
data the live path does not have. At 0.2 SOL the AMM impact is 0.21 %, so there
is nothing left for it to catch.

This is an amendment, not a retune: no canary trade exists, the sample is empty,
and the change makes the contract testable rather than decorative.

## 3. Size and risk caps

| cap | value |
|---|---|
| notional per trade | **0.1 SOL** |
| `max_open` | **1** |
| maximum deployed exposure | **0.1 SOL** |
| dedicated wallet funding | **0.4 SOL** (position + reserve + one bad day of gas) |
| minimum wallet reserve | **0.05 SOL** |
| daily realised loss cap | **0.15 SOL** |
| slippage | 50 bps, ladder capped at 100 bps |
| priority fee | explicit at launch, frozen in the run fingerprint |
| Jito tip | explicit at launch (0 allowed), frozen in the run fingerprint |
| priority + tip + network fee | **≤ 0.0025 SOL** per trade (`--live-max-fee-sol`) |
| wallet drift alert / entry block | 0.05 SOL |
| wallet reconcile interval | 300 s |
| close on `SIGTERM` | on, 30 s deadline |

Why 0.1 SOL and not the 0.02 SOL of the v4 canary: at 0.02 SOL a realistic
priority fee plus tip is 0.5–2.5 % of notional, which is a full side of the
modelled fee, so the canary would measure fee drag instead of fill quality.
0.1 SOL keeps fixed costs near 0.5 % while staying the size the 112-trade paper
sample was measured at, so paper and live are comparable trade for trade.

The cap consequences are accepted, not hidden: the sample's worst paper trade
is −39.8 % (−0.0398 SOL at 0.1), a −60 % crash is −0.06 SOL, and three of those
in a UTC day reach the 0.15 cap. At 0.2 SOL the first tail event would already
breach a 0.05 cap, which is why 0.2 is refused at this stage.

`max_open 1` is a measurement choice, not a return choice: in the paper sample
`max_open 1` would have blocked 3 of 108 entries (2.8 %), so it costs almost no
sample while keeping the exposure trivial to reason about.

## 4. Activation gates (all required)

- [ ] This document is committed on `main` **before** the first live trade.
- [ ] A dedicated canary wallet is created; it holds exactly 0.4 SOL.
- [ ] `SOLANA_PRIVATE_KEY` and `SOLANA_RPC_URL` are set in the VPS `.env`
      (never committed, never printed).
- [ ] `LIVE_TRADING_ENABLED=1` is set for the canary app only.
- [ ] A separate app and run directory exist:
      `output/live/stream_migrate_v8_firstprint05_canary01`.
- [ ] `--mode live --execute` is in the app command; the paper app 51 is
      untouched and keeps running.
- [ ] The first live trade is placed **manually** by the operator, not by an
      automatic restart, and the signature is checked against the wallet.
- [ ] A named operator watches the first session; the kill switch
      (`oxmgr stop <app>`) has been tested on the canary app.
- [ ] The paper comparator is read and recorded at activation:
      `python3 src/v8_regime_monitor.py --run-dir output/paper/<v8 run>`.

If any box is false, the canary is **not active**.

## 5. Endpoints and stop rules

Primary endpoints, measured on executed fills only:

1. **Buy confirmation rate** and **sell confirmation rate**, target
   **≥ 95 %** each. A partial fill (`fill_ratio < 0.95`) counts as a failed
   confirmation for this endpoint (G3 partial).
2. **Haircut**: executed PnL on the mints the paper lane also traded, as a
   fraction of the paper PnL on those same mints. Target: executed PnL > 0 and
   **≥ 50 %** of paper.
3. **Latency** `order → signed → confirmed`, p50/p90, recorded per trade (G5).
4. **Unknown states**: zero unresolved broadcasts, zero unsellable positions,
   zero wallet/state mismatches.
5. **Fee completeness**: `fees_known = true` on every closed trade.

Stop immediately, write `NOTE.md`, keep the sample unpooled:

- any double spend, or a position that cannot be sold after the bounded retries;
- wallet/state mismatch above 0.05 SOL, or any unresolved `unknown` intent;
- the daily realised loss cap (0.15 SOL) — stops **new entries** for the rest
  of the UTC day, open positions still exit;
- `p90 order → confirmed > 500 ms`, or any single entry above 1 s (3.3× the
  150 ms entry deadline; a slow fill is an entry at a worse price);
- after 15 closed trades, executed PnL < 0 or haircut < 50 % — the execution
  path is eating the edge, and the remaining 15 trades would only confirm it.

At 30 closed trades:

- **pass**: ≥ 95 % confirmed both sides, zero unknown states, executed PnL > 0,
  PF ≥ 1.20, haircut ≥ 50 %. A pass says only that the execution path behaved
  within these tolerances at 0.1 SOL. **Scaling is a separate decision** with
  its own pre-registration.
- **fail**: anything else. The canary is not extended, and the paper sample is
  not reinterpreted by it.

## 6. Contamination guard

The paper lane keeps running with the same 150 ms deadline. Running two lanes
on one host doubles the Jupiter quote load and can push the paper `delay_ms`
distribution, which would corrupt the only forward sample.

Before starting, record the paper lane's `delay_ms` p50/p90. While the canary
runs, re-read it daily. If p90 rises by more than 50 ms, stop the canary and
move it to a second host (`docs/VPS_MIGRATION.md`), or stop the paper lane
first. Never point two processes at one run directory.

## 7. Never pooled

The canary is its own app, its own run directory and its own line in every
report. It is never merged with paper v8 or any earlier sample, and a passing
canary never authorises live scaling on its own.

## 8. Launch configuration

The canary limits live in one place: `CANARY_V8` in
`src/stream_migrate_lane.py`. `--preset canary-v8` applies the whole set, and
`deploy/canary_v8.sh` is the only supported launcher:

```bash
RUN_DIR=/srv/canary/v8 \
PRIORITY_FEE_LAMPORTS=<decided value> \
JITO_TIP_LAMPORTS=<decided value, 0 for no tip> \
ENV_FILE=/srv/canary/.env \
bash deploy/canary_v8.sh
```

The preset sets the 0.1 SOL notional, `max_open 1`, the 0.15 SOL daily loss cap,
the 30 s horizon, the 0.5 SOL first-print gate, the 150 ms deadline, the 3×
price-gap entry guard (§2a; the 25 % impact ceiling is pinned but inert), the
0.05 SOL wallet drift alert / entry block, the 300 s
reconcile interval, and the 30 s close-on-stop deadline. It also pins the whole
experimental fingerprint — feed URL, 250 ms tick, quote checks and the 50/100
bps quote ladder with its 8 s timeout — and a test fails if a fingerprint field
is added without a pinned canary value. It still requires `--execute` and
`LIVE_TRADING_ENABLED=1`, and it refuses the default paper run directory and
the frozen paper samples. Do not add the limits as loose CLI flags.

The priority fee and the Jito tip are deliberately **not** in `CANARY_V8`: the
preregistration requires the fee to be chosen explicitly, so the preset refuses
to start until both `--live-priority-fee-lamports` and
`--live-jito-tip-lamports` are supplied. The launcher takes them from
`PRIORITY_FEE_LAMPORTS` and `JITO_TIP_LAMPORTS` and does not forward extra
arguments, so a stray flag cannot weaken the reconciliation or shutdown
contract. Whatever values are chosen are frozen in the run's strategy
fingerprint and a later restart with different values is refused.

The priority fee plus the Jito tip plus the base network fee must not exceed
`--live-max-fee-sol`, pinned at **0.0025 SOL** (2.5 % of the 0.1 SOL notional).
The startup check refuses a fee policy above that, and the entry preflight
requires `notional + reserve + priority fee + tip + network fee + ATA rent`
before it will send an order, so fixed costs can never dip into the 0.05 SOL
reserve.
