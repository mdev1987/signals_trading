# Implementation status — entry exitability experiment v1

Source of truth: `ENTRY_EXITABILITY_GATE_PREREGISTRATION.txt` (as supplied)
and the Stage A review brief. See `docs/ENTRY_EXITABILITY_STAGE_A.md` for the
Stage A run book.

Status: **Stage A closed early 2026-12-02. Stage B is closed. The
`0.70x / 5 s` exit variant was not deployed.** The archived dataset is
`output/paper/stage_a_entry_exitability_final_20261202/` on the VPS (not
committed). See "Result" below.

## Result (2026-12-02, early stop)

Stage A ran as the sole lane from 2026-11-30 22:23 UTC to 2026-12-02
03:56 UTC and was stopped deliberately at **322 observations over 3 UTC
days** (target 500 / 5 days). The report is `INCOMPLETE` by design; this is
an early stop, not a completed Stage A.

| metric | value |
| --- | ---: |
| started / observation / outcome | 322 / 322 / 322 |
| incomplete | 0 |
| paired valid-quote coverage | 100.00 % |
| PASS | 322 (100 %) |
| `would_reject` | 0 |
| exitability ratio median / min | 0.9917 / 0.9074 |
| dust (`<= 0.01`) | 0 |

The Stage A question is answered: entry-time exitability does not separate
the eventual catastrophes, so a Stage B entry gate would reject nothing. The
lane was stopped on futility, not on a gate pass. The concurrent frozen
strategy closed 322 trades at **-1.154 SOL** (68.0 % win rate, catastrophic
31.4 %, integrity `VALID`).

The retirement decision is separate and stronger: the V2 quote-guard replay
(659 trades) shows the strategy is approximately flat **before** the
1.25 %/side cost model (~-0.10 SOL on 66.7 SOL traded), and the catastrophic
tail is a single-interval cliff (94 % of collapses lose more than 0.50 of
executable value in one 15 s step). No entry gate and no reactive exit
overlay can create a gross edge. See `docs/QUOTE_GUARD_070_5S.md`
(addendum) and the archive README.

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

## Not implemented (closed)

- Stage B paired paper books (control frozen lane vs treatment gated lane) and
  the final report / acceptance run. **Closed without a sample**: Stage A found
  zero dust and zero `would_reject`, so the treatment book would be identical
  to the control. Gate mode remains in code but is **not to be used**.
- Token age in the capture record: the scanner card does not carry it, so it is
  recorded as `null` and reported as `unavailable`.
- `0.70x / 5 s` exit variant: **not deployed**; its pre-registration is closed
  without a sample (see the addendum in `docs/QUOTE_GUARD_070_5S.md`).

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
