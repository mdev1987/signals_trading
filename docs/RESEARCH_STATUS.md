# Research status — 2026-12-02

Status: **stream migrate lane running in paper (deployed 2026-12-02); the
channel strategy remains parked.** This page is the entry point for anyone
reopening the project; it records what was tested, what failed, and what would
have to be true to start again.

## What is deployed

The **stream migrate lane** (`src/stream_migrate_lane.py`, rule
`scanner_pumpfun_amm_migrate_liquidity_v1`) runs in paper on the VPS. It trades
WSOL-quoted pump.fun migrations with `quoteInPool >= 30 SOL`, 60 s hold, and
records RugCheck/Helius on every migration; CabalSpy is sampled out pending a
credit budget. Every buy and sell is quoted through Jupiter, Telegram reports
start/pause/open/close/stop, and the current sample is
`output/paper/stream_migrate_v2_quote_gate` (the pre-quote v1 run, 7 closed
trades at −0.0814 SOL plus one position still open at the handover, is never
pooled). The old channel lane is stopped (`oxmgr app 36`, status
`stopped`), and no strategy is authorised for `--mode live`.

## Retired on evidence

| strategy | verdict | why |
| --- | --- | --- |
| `scanner_pumpfun_amm` (frozen 5-min, TP50, quote-guard, V2) | **retired** | Stage A early-stopped at 322/500 with −1.154 SOL; V2 exit replay has no gross edge; the catastrophic tail is a 15 s cliff |
| `scanner_pumpfun_amm_entry_exitability_v1` (Stage A shadow) | **closed** | 0/322 dust, 100 % PASS — the entry was never the exitability problem |
| `quote_guard_0.70x_5s` | **closed without a sample** | never deployed; superseded by the cliff result |

Evidence: `SCANNER_EVIDENCE.md`, `ENTRY_EXITABILITY_IMPL.md`,
`ENTRY_EXITABILITY_STAGE_A.md`, `QUOTE_GUARD_070_5S.md`, `EXIT_POLICY_STUDY.md`.
Final archive: `output/paper/stage_a_entry_exitability_final_20261202/` on the
VPS (13 MB: reports, trades/entries/skips/signals, recovery DB, Debot data).

## Positive result — stream migrate lane (`STREAM_MIGRATE_LANE.md`)

New signal source: the PumpAPI websocket, not the Telegram channel. Trigger is
a **migration** out of the pump.fun bonding curve, gated on
`quoteInPool >= 30 SOL`, held **60 s**, fees 1.25 %/side, 0.1 SOL.

| day | n | median | win | cat | PF | PnL SOL |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 11-18 | 652 | +3.3 % | 58.4 % | 7.4 % | 1.94 | +8.70 |
| 11-19 | 814 | +6.4 % | 64.9 % | 10.4 % | 1.97 | +11.10 |
| 11-20 | 791 | +4.0 % | 58.3 % | 18.8 % | 1.18 | +1.59 |
| 11-21 | 724 | +7.7 % | 64.2 % | 12.3 % | 1.76 | +7.40 |
| 11-22 | 645 | +5.2 % | 61.1 % | 13.0 % | 1.40 | +3.40 |

**5/5 days positive, +32.19 SOL on 3,626 trades.** The threshold was fixed on
11-21/22 and confirmed on 11-18/19/20. `create` events are not traded (84.5 %
have no print at 5 min). The `init_buy >= 1` filter looked strong on one day
and failed to replicate, so it is not used.

This is a 60 s post-migration pop, right-skewed (median +5 %, mean +12 %), not
a hold. The external filters (RugCheck/Helius/CabalSpy) take 2–4 s and cannot
gate the 60 s entry; a 4 s delay cuts the day-19 PnL from +6.17 to +0.58 SOL.
They can gate a 300 s hold (PF 1.48 at 4 s delay) or be recorded alongside the
fast lane. **The fast 60 s lane is deployed in paper; the design fork is
closed.**

## Tested and negative — do not re-run as if new

1. **Exit overlays** (`EXIT_POLICY_STUDY.md`, cliff addendum in
   `QUOTE_GUARD_070_5S.md`). 94 % of catastrophic collapses complete inside one
   15 s interval, and the pre-collapse quote ratio is ~1.09. Trailing stops,
   partial TPs and faster guards cannot catch the tail; the best rule still
   lost money before costs.
2. **Entry-feature screen** (`ENTRY_FEATURE_SCREEN.md`). 21 card/history
   features, V2 for discovery and Stage A for confirmation. The features that
   separate in one sample reverse in the other; the two same-direction
   near-misses (`mcap_usd`, `entry_reference_deviation_pct`) are 63–71 %
   missing and degenerate respectively. **0 candidates.**
3. **Debot per-token snapshot** (`DEBOT_SNAPSHOTS.md`). Liquidity, holders and
   market cap are identical between catastrophic and other trades; rank and
   heatmap feeds do not join to the trades (0–1/322 overlap).
4. **Price-trace + partial TP + trailing SL + duration extension**
   (`EXIT_POLICY_STUDY.md`, 2026-12-02 addendum). The exact 10-minute rule
   (50 % at +50 %, 25 % trail, 0.50 stop, extend to 15 min while net
   profitable) loses **−26.27 SOL at 60 s freshness and −29.86 SOL at 5 s** on
   982 trades, with 47.6–50.2 % catastrophic. 58–62 % of trades have a deadline
   leg with no fresh print and are written off; the trailing stop fires only
   30/982 times. **Rejected.**
5. **Established-token short-horizon momentum**
   (`ESTABLISHED_FEASIBILITY.md`). 18 liquid established pools, 34,527
   five-minute bars, 10 variants × 5 horizons, 0.70 %/side base cost. Only
   baseline and trend reach 200 trades; both are negative at every horizon and
   the best adequately sampled gross is +0.130 %, far below the round trip.
   **Kill.**

## What the negative results say

- The fresh-launch card signal has no entry-time separator, no exit overlay and
  no gross edge. Adding another filter to it would be data dredging.
- Changing segment to established tokens removes the cliff but also removes the
  volatility that could pay the 0.8–1.4 % round trip at 5–120 minutes.
- The binding constraint is **cost versus move size**, not signal detection.
  Any reopening needs a signal whose gross move is materially larger than the
  round trip.

## What would justify reopening

One of these, with a pre-registration written **before** the data is read:

- A **different signal source** with a plausible gross move > ~1.5 % per trade
  (for example wallet-follow / copy-trading on verified KOL or smart-money
  wallets), which needs its own PIT pipeline and its own sample.
- A **materially longer horizon** (4 h–1 day) where the gross move can exceed
  the round trip, which needs 90+ days of bars and accepts a different risk
  profile (capital, drawdown, funding).
- A **measured cost model** from a funded round trip on the throwaway wallet
  (fill-vs-quote slippage is still unmeasured; only the 0.40 %/side explicit fee
  is known).

Anything else — another fresh-launch channel, another filter on the same card,
another exit tweak — is the same market segment and inherits the same cliff.

## Housekeeping

- Local repo and VPS are on the same commit; `output/`, `.env`, `config.ini`
  and Telethon sessions are not tracked.
- The Stage A lane command is preserved in the archive as `oxfile.stage_a.toml`
  and is not the tracked `oxfile.toml`. Do not `--resume` the old lane.
- One Telegram `getUpdates` poller at a time; none is running while parked.
