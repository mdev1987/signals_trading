# Implementation status — entry exitability experiment v1

Source of truth: `ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt` (as supplied)
and the Stage A review brief. See `docs/ENTRY_EXITABILITY_STAGE_A.md` for the
Stage A run book.

Status: **Stage A implemented and tested; not yet run. Stage B is blocked.**

## Implemented

| task | state |
| --- | --- |
| register `scanner_pumpfun_amm_entry_exitability_v1` | done (`src/paper_bot/signals.py`) — supported, scanner family, paper-only |
| pure gate decision (`src/paper_bot/entry_exitability.py`) | done — PASS / REJECT_DUST / REJECT_NO_ROUTE / REJECT_QUOTE_UNAVAILABLE / REJECT_STALE / REJECT_INVALID; frozen `DUST_RATIO_MAX = 0.01`, `MAX_PAIR_ELAPSED_MS = 3_000`; integer-safe dust boundary; fail closed |
| exact raw sell quote (`src/paper_bot/quotes.py`) | done — `JupiterQuoteProvider.sell_quote_raw` consumes the buy quote's exact raw token output; no float round-trip |
| Stage A shadow capture (`src/paper_bot/entry_exitability_shadow.py`) | done — bounded async workers, non-blocking enqueue, per-quote timeout, dedup, durable `started`/`observation`/`outcome`/`incomplete` records, restart recovery, health counters |
| Stage A report (`src/entry_exitability_shadow_report.py`) | done — coverage, failure categories, latency, classification, ratio distribution, buckets, target status |
| engine wiring (`src/paper_bot/engine.py`) | done — gate runner for Stage B and shadow enqueue at the entry decision; shadow failures cannot affect trading |
| config plumbing (`src/paper_bot/live.py`, `src/paper_bot/__main__.py`) | done — `--entry-exitability-mode {off,shadow,gate}` plus bounded-resource flags; mode is in the recovery fingerprint |

## Not yet implemented

- Stage B paired paper books (control frozen lane vs treatment gated lane) and
  the final report / acceptance run. Gate mode exists in code but is **not to be
  used** until Stage A is reviewed.
- Token age in the capture record: the scanner card does not carry it, so it is
  recorded as `null` and reported as `unavailable`.

## Test state

- `src/tests/test_entry_exitability.py`: classification matrix, engine wiring,
  fail-closed, frozen-lane isolation, config validation.
- `src/tests/test_entry_exitability_shadow.py`: integer dust boundary, stale
  boundary, failure mapping, exact buy-output reuse, non-blocking enqueue,
  timeout classification, bounded concurrency, dedup, restart recovery,
  trade-decision isolation, report aggregation.

Full suite: **816 passed, 74 subtests passed**; `ruff check .` clean.

## Live-bot note

The running `scanner_pumpfun_amm_tp50_quote_guard` process was **not** restarted
and is untouched. Shadow capture only attaches to the pre-registered experiment
lane when `--entry-exitability-mode shadow` is explicitly set; every other lane
is inert.
