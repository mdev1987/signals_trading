# Shadow rules and sequential power reporting

Status: **research infrastructure only.** Neither tool touches a running lane,
a gate, a cost constant or the active `stream_migrate_v8_nocap_20261216`
sample. Live trading stays off.

## 1. Counterfactual shadow ledger (`src/shadow_rules.py`)

A shadow rule re-prices the **same** closed parent trades under an alternative
exit rule. It is not an independent sample, and its trade outcomes are dependent
on the parent rows. Every row and summary therefore carries:

```json
{
  "same_parent_stream": true,
  "independent_sample": false,
  "dependent_samples": true,
  "promotion_eligible": false
}
```

Rules implemented:

| rule | data needed | evaluation |
|---|---|---|
| `horizon_parent_baseline` | parent `trades.jsonl` | exact copy of the parent row, marked `evaluated_copy_of_parent` |
| `hard_stop` | `marks.jsonl` (`min_px` / `min_ret`) or ordered mark points | if ordered points exist, first mark crossing the stop; otherwise threshold bound from `min_ret`/`min_px`, explicitly labelled `threshold_bound_from_min_ret` |
| `ratchet` | ordered mark points (`marks`/`points`/`path`) | after `activation_ret`, first mark at or below `peak × (1 − giveback)`; unavailable without ordered marks, labelled `unavailable_needs_ordered_mark_path` |

Rows are written to a caller-supplied `--out` path, never into the run directory
by default. Example:

```bash
env PYTHONPATH=src .venv/bin/python src/shadow_rules.py \
    --run-dir output/paper/stream_migrate_v8_nocap_20261216 \
    --stops 0.15,0.25,0.35 \
    --ratchets 0.25:0.20 \
    --out output/studies/shadow_nocap.jsonl --json
```

**Promotion rule:** do not promote a variant because its in-sample shadow PF is
high. The summary carries the warning in machine-readable form, and rows record
the parent trade key and parent PnL so every shadow result remains linked to the
parent sample.

## 2. Sequential / power report (`src/power_gate.py`)

The minimum meaningful effect (MME) must be passed explicitly and comes from a
pre-registered criterion:

```bash
env PYTHONPATH=src .venv/bin/python src/power_gate.py \
    --run-dir output/paper/stream_migrate_v8_nocap_20261216 \
    --mme-sol 0.005 --planned-n 300 --block-key day --json
```

Behavior:

* missing/non-finite `--mme-sol` fails closed (exit code 2); the MME is never
  derived from the sample mean;
* uncertainty resamples **whole day blocks** (or `regime` / `day_regime`
  blocks) with a fixed seed, reporting block-bootstrap SE, 90 % and 95 % mean
  CIs and each block's contribution;
* fewer than two blocks marks `blocked_uncertainty_valid: false` and withholds
  the sequential statistic instead of pretending trades are independent;
* the sequential statistic is
  `z_vs_mme = (mean_pnl − mme) / blocked_se` with an O'Brien-Fleming-shaped
  monitoring boundary `z_alpha / sqrt(min(n / planned_n, 1))`; status reports
  whether the boundary was crossed and whether the read is interim or at plan.
  The row explicitly sets `exact_type_i_error_control: false`: the
  block-bootstrap SE is not a Brownian canonical process and repeated looks are
  dependent, so the boundary is monitoring evidence, not a family-wise error
  guarantee;
* the report explicitly states that a checkpoint is a keep/stop decision, not
  an edge declaration, and that a shadow/dependent variant is not an
  independent sample.

This gives the checkpoint review the pre-registered effect size, the sequential
statistic, and day/regime-blocked uncertainty without converting any of them
into a promotion from in-sample results.
