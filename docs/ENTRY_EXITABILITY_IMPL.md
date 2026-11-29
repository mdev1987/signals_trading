# Implementation status — entry exitability gate v1

Source of truth: `ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt` (as supplied).

Status: **implementation started, tests green, experiment not yet run.**

## Implemented (this session)

| task | state |
| --- | --- |
| register `scanner_pumpfun_amm_entry_exitability_v1` | done (`src/paper_bot/signals.py`) — supported, scanner family, paper-only |
| pure gate decision (`src/paper_bot/entry_exitability.py`) | done — PASS / REJECT_DUST / REJECT_NO_ROUTE / REJECT_QUOTE_UNAVAILABLE / REJECT_STALE / REJECT_INVALID; frozen `DUST_RATIO_MAX = 0.01`, `MAX_PAIR_ELAPSED_MS = 3_000`; fail closed |
| engine wiring (`src/paper_bot/engine.py`) | done — gate runner in the entry path, runs after the buy quote and before the preflight/reserve; subsumes the preflight economics check for this lane |
| config plumbing (`src/paper_bot/live.py`) | done — `LiveConfig`/`EngineConfig` fields; gate auto-enabled only for the experiment rule |

## Not yet implemented

- Stage A shadow quote capture (record gate decisions without blocking entries).
- Stage B paired paper books (control frozen lane vs treatment gated lane) and
  the final report / acceptance run.
- Quote-pair latency/audit plumbing beyond what the existing preflight already
  provides (`quoted_at_ms` provenance is available on `FillQuote`).

## Test state

`src/tests/test_entry_exitability.py` (new): 13 tests — classification matrix,
engine wiring, fail-closed, frozen-lane isolation, config validation.

Full suite: **794 passed, 74 subtests passed**; `ruff check .` clean.

## Live-bot note

The running `scanner_pumpfun_amm_tp50_quote_guard` process was **not** restarted and
is untouched; the new branch is inert for that lane (its rule is not the experiment
lane and the gate flag is off).
