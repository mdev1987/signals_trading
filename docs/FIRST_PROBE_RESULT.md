# Result of the frozen L1 run: first probe `entry + 2 s` vs `entry + 15 s`

Status: **run complete; closed (not a ship candidate).** Paper only. Nothing here
changes the deployed lane, any gate, any threshold, the cost model, or any frozen
verdict; nothing is pooled, nothing is shipped, nothing about
`scanner_pumpfun_amm` or the running
`scanner_pumpfun_amm_tp50_quote_guard` lane changed.

Run date: **2026-11-29** (second run of `src/first_probe_counterfactual.py`).

## Acceptance block from `docs/ENTRY2S_LANE.md`, restated

L1 is a **ship-candidate** only if, on the unpooled holdout, all of:

1. +2 s lowers already-unsellable-at-first-probe by **≥ 3 pp** vs +15 s on the same
   mints;
2. it does **not** lower full-horizon net-of-fee mean return;
3. catastrophic rate does **not** rise;
4. result holds on day-split and mint-split;
5. real all-in fee already measured.

## Result

Cohort: closed `scanner_pumpfun_amm_tp50_quote_guard` trades, one row per mint,
evaluated on UTC days 2026-11-28 and 2026-11-29.

| reading | +2 s unsellable | +15 s unsellable | Δ |
| --- | ---: | ---: | ---: |
| measured (dust quote ⇒ unsellable; missing quote ⇒ not measurable) | **0 / 380 (0.00 %)** | **3 / 379 (0.79 %)** | **−0.79 pp** |
| strict (missing quote also ⇒ unsellable; literal "no_route") | **4 / 380 (1.05 %)** | **9 / 379 (2.37 %)** | **−1.32 pp** |

Primary acceptance: **FAILED** on both readings (bar: ≥ 3 pp; measured −0.79 pp,
strict −1.32 pp).

Secondary: full-horizon net-of-fee mean return was **unchanged** by the probe
(−0.01638 for early, late and recorded arms alike), and the catastrophic rate did
not rise (21.84 %). Those two acceptance conditions therefore held; the blocker was
condition 1.

Day split: the unsellable cases (strict) all fall on 2026-11-29 (4 at +2 s, 6 at
+15 s); none on 2026-11-28. Mint split: the discordant pairs are few (McNemar
exact p = 0.0625).

## Validation

The replay-reconstructed full-size sell at +15 s matched the Jupiter quote the lane
itself recorded at its first probe for **366 mints** with a quote: median relative
deviation **0.099 %**, **99.2 %** of mints within 5 %.

That is what licenses the +2 s arm. The replay model is therefore trustworthy, and
the small −0.79/−1.32 pp effect is a real probe-time signal, not a modelling error.

## Interpretation (honest, pre-registered framing)

1. The effect is small: the +2 s first probe removes only ~0.8–1.3 pp of
   already-unsellable positions, against a bar of 3 pp.
2. Where it could not matter — because the pre-registered rule only *acts* on an
   unsellable probe — the effect on PnL was nil: the mean return is unchanged.
3. The positions that *are* unsellable by +15 s but sellable by +2 s (5 mints,
   strict reading) all terminated at −100 %; under the frozen +2 s rule they are not
   unsellable at +2 s, so the rule does not catch them. A rule that exits at +2 s
   *because the pool is thin for the position* would be a different change, and
   testing that requires a **new pre-registration on a new sample** — not a revision
   of this run.

## Decision

- L1 **closed** (did not clear the frozen acceptance bar). No new lane, no gate, no
  threshold, no probe time of the running strategy is proposed here.
- The fee gate from `docs/POOL_FEE_MEASUREMENT.md` has since **passed**, so the
  ordered step list in `docs/ENTRY2S_LANE.md` can proceed past the fee step.
- The next honest step remains the counterfactual-PnL step (streamed replay +
  realized counterfactual) before any decision to ship the +2 s rule.

## Change control

Any change to lane, probe time, threshold, cohort, split, metric, fee, replay rule or
acceptance after this run is a **new** pre-registration on a **new** sample — not a
revision of L1.
