# Losing-token review (Helius labels, no new network calls)

Status: **review tool, read-only, research only.** No new Helius request load
(the tool joins the existing artifacts: `output/early_flow` flows cache and
`output/dev_labels` label file). **RugCheck** could not be reached from this
environment (`api.rugcheck.pro` unresolvable), so the review is **Helius-based
on-chain context only**; no cross-check with the RugCheck API is performed.

## What it does

1. Loads rug-loser labels (`output/dev_labels/rug_dev_labels.jsonl`; cohort =
   300 catastrophic tokens from the pre-registered `sold_share_15s` study).
2. Selects losing tokens (`return_pct <= -90 %`).
3. Emits `output/losing_token_review/review.jsonl` (per-token review: dev
   wallets with labels/confidence, early sellers 15/60 s, funded recipients,
   insider recipients, no-early-distribution flag, possible-LP-pull, mechanism).
4. Emits `output/losing_token_review/summary.md`.

## Results (of the 300 rug losers)

- losing tokens: **300**
- with dev involvement: **295**; no early distribution: **5**; mechanism
  distribution: 295 `dev_involved`, 5 `no_early_distribution`; no LP-pull.
- dev-wallet entries: 303 across 254 unique wallets.

## Read

- 295/300 losers have a creator/launcher/pool-seeder dev wallet; the 5
  `no_early_distribution` losers are the structural "already unsellable at entry"
  slice.
- This is a **review**, not a filter; **no losing-signal filter was added**, per
  the pre-registered posture.

## Reproduction

```bash
env PYTHONPATH=src .venv/bin/python src/losing_token_review.py
env PYTHONPATH=src .venv/bin/python -m pytest -q src/tests/test_losing_token_review.py
```
