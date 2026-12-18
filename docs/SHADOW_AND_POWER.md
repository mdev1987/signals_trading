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

**Mark provenance is an explicit input** (`mark_provenance`: `unfiltered`,
`pool_locked`, or `both`; the CLI default is `both`). Every row is tagged with
`mark_provenance`, and summaries live in separate `views.unfiltered` and
`views.pool_locked` blocks that are never merged:

| provenance / rule | data needed | evaluation |
|---|---|---|
| `unfiltered` baseline `horizon_parent_baseline` | parent `trades.jsonl` | exact copy of the parent row, marked `evaluated_copy_of_parent` |
| `pool_locked` baseline `horizon_pool_locked_baseline` | trade `migration_pool_id`, `entry_pool_locked`, `shadow_locked_status` / `shadow_locked_exit_px` | selected-pool entry/exit marks; unavailable when entry or locked status is missing/foreign |
| `hard_stop` (both views) | ordered points or `marks.jsonl` min range | unfiltered uses `min_px`/`min_ret` and parent exit; pool-locked uses only `shadow_locked_min_px`/ordered locked points and the selected-pool exit, failing closed without locked provenance |
| `ratchet` (both views) | ordered mark points (`marks`/`points`/`path` for unfiltered; locked ordered keys for pool-locked) | after `activation_ret`, first mark at or below `peak × (1 − giveback)`; unavailable without ordered marks |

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

**Scope limit:** this is a post-close counterfactual ledger over closed parent
trades. It is not yet a full prospective shadow engine for rejected entry
candidates or live pool-health events; those capabilities require a separate
prospective design and run-dir contract.

The current lane's `_append_mark()` writes only `shadow_locked_min_px`,
`shadow_locked_max_px` and `shadow_locked_marks_n`, not an ordered pool-locked
price path. Pool-locked ratchet rows are therefore reported unavailable on
normal lane-generated `marks.jsonl`; a future ratchet study must first record
an ordered selected-pool mark stream.

Timestamp integrity is explicit. Restored pool-locked marks are sanitized
against `entry_ts <= ts <= entry_ts + horizon_ms`: an invalid persisted latest,
min or max mark is dropped and the newest remaining valid mark is recovered,
or the row fails closed when none survives. Trade and mark rows carry
`shadow_locked_marks_validated` and `shadow_locked_marks_unvalidated_n`;
legacy states written before timestamp validation report their historical
count as unvalidated instead of claiming a clean history. Entry quotes keep the
entry-time snapshot, while post-entry sell measurements (`roundtrip` and
`exit`) require `position.entry_ts <= snapshot.timestamp_ms <=
position.entry_ts + horizon_ms` and fail closed otherwise. Locked snapshots
update only inside that window — including while an accepted entry is still
waiting on its Jupiter quote, anchored on `pending.accepted_ts` — and never
replace a newer snapshot with an older one.

## 2. Sequential / power report (`src/power_gate.py`)

The minimum meaningful effect (MME) must be passed explicitly and comes from a
pre-registered criterion:

```bash
env PYTHONPATH=src .venv/bin/python src/power_gate.py \
    --run-dir output/paper/stream_migrate_v8_nocap_20261216 \
    --mme-sol 0.005 --planned-n 300 --block-key day --json

# sample-size planner (no trades file needed)
env PYTHONPATH=src .venv/bin/python src/power_gate.py \
    --mme-sol 0.005 --plan-sigma-sol 0.05 --plan-power 0.80 \
    --plan-design-effect 1.5 --json
```

Behavior:

* missing/non-finite `--mme-sol` fails closed (exit code 2); the MME is never
  derived from the sample mean;
* the pre-registration **sample-size planner** is a separate function
  `plan_sample_size()` / `--plan-sigma-sol` mode:
  `planned_n = ceil(design_effect * ((z_alpha + z_power) * sigma / delta)^2)`
  with explicit sigma, MME, `--plan-power`, one/two-sided alpha and a
  `--plan-design-effect >= 1` for trade dependence (e.g. clustered blocks
  `1 + (m - 1) * ICC`); it also reports the simple `(2 sigma / delta)^2`
  reference without using the observed sample mean;
* uncertainty resamples **whole day blocks** (or `regime` / `day_regime`
  blocks) with a fixed seed, reporting block-bootstrap SE, 90 % and 95 % mean
  CIs and each block's contribution;
* fewer than two blocks marks `blocked_uncertainty_valid: false` and withholds
  the sequential statistic instead of pretending trades are independent;
* two blocks through 9 blocks are explicitly **preliminary**
  (`blocked_inference_quality: preliminary_low_block_count`,
  `blocked_uncertainty_preliminary: true`,
  `blocked_uncertainty_reliable_for_consequential_decisions: false`) with
  `minimum_reliable_blocks = 10`; ten blocks is an operational minimum, not a
  mathematical guarantee of reliable inference, and two blocks technically
  identify a between-block variance but are not stable cluster-bootstrap
  inference for a consequential decision;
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
