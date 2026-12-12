# v9-ratchet — trailing exit: pre-registration and archive screen

Status: **pre-registered 2026-12-12, before the screen is read.** Report-only.
No lane change, no new run, live trading stays disabled. This does not touch
v8, the frozen samples, or any gate.

## 1. Why this and not a second hard stop

The v9 hard-stop screen (see `docs/V9_PREREGISTRATION.md`) rejected a fixed
stop: it clipped winners and was not positive on both archive windows. The
mechanism was wrong for the data. A fixed stop sells winners that dip before
they run.

What the fresh forward sample (`stream_migrate_v8_firstprint05_20261211`,
48 closes) actually shows:

* **48 / 48 exits are the 30 s horizon.** There is no early exit at all, so a
  winner is always sold at whatever the 30 s mark is and a loser is always
  carried the full 30 s.
* The result is one burst then give-back: +0.2416 SOL in the
  Dec 11 22:00–00:00 window, the rest of the 19 h ≈ flat-to-down.
* **5 of 48 trades end below −10 % and cost −0.1420 SOL — 83 % of every
  dollar lost.** The other 43 trades net +0.3731.
* The print mark is close to the sellable mark (direct `pump-amm` round trip
  +3.43 %/trade after 2 × 1.2 % AMM fee, print mark +7.47 %), so the loss is
  **not** a marking or cost artifact — it is the exit distribution.

The right tail is already there (one +99 %); the problem is that the exit has
no way to *keep* a gain once the mark turns. A **ratchet** (trail the running
peak, exit on reversal) is the one mechanism that addresses that without a
pre-entry rule — and every entry-feature screen so far has found nothing
(`docs/ENTRY_FEATURE_SCREEN.md`: 0 candidates; `docs/EARLY_FLOW_STUDY.md`).

## 2. The only change under test

| field | value |
| --- | --- |
| trigger | at the 250 ms exit evaluation, `mark <= peak * (1 - trail)` |
| action | sell the full position at that mark, through the normal exit path |
| parameter | `trail`, one value, frozen before any forward run |
| peak | highest mark since the entry print (starts at the entry print) |
| hard cap | `max_hold_s`, a declared design constant (not swept) |
| everything else | **identical to v8**: 0.5 SOL first print, 150 ms deadline, `pump-amm`, 0.1 SOL, 1.25 %/side, 10 max open |

Costs never move the trigger: the trail compares raw marks to the raw entry
print; entry/exit slippage and fees are applied after the exit is chosen.

## 3. Frozen parameters

Declared before the screen is read. Changing any row is a new pre-registration.

| item | value |
| --- | --- |
| baseline | v8, 30 s horizon, no trail |
| extension reference | `max_hold_s = 60`, trail disabled (never triggers) |
| ratchet grid | `max_hold_s = 60`, `trail ∈ {0.10, 0.15, 0.20, 0.25, 0.35, 0.50}` |
| windows | `2026-11-21 00–09` (local, the v9 window) and `2026-11-22 00–09` (local, disjoint day) |
| cost | `--entry-slippage-bps 50 --exit-slippage-bps 50`, fee 1.25 %/side |
| statistics | the `summarize` block, plus `trail_exits` and `trail_winners` |

Both archive days were used to develop the entry gate, so this screen is
**in-sample** by construction. It sizes the effect and rejects an idea; it
cannot prove edge. Never pooled with v8 or any frozen sample.

Windows note: the v9 hard-stop screen used a VPS `2026-12-11 02–11` window.
Those archives were deleted after that screen and are not available locally, so
this screen uses two **local** disjoint days instead. The 12-11 window is added
if the replay download completes; it is reported separately and changes
nothing about the rule.

## 4. Decision rule

Promote a single frozen `trail` to its own pre-registered forward lane only if
**all** hold:

1. The chosen `trail` is PnL-positive on **both** windows at 50 bps/side.
2. It improves `tail40` versus the 30 s baseline on both windows.
3. Its top-5 PnL concentration is not worse than the baseline's by more than
   the tail saving.
4. The winner it protects is visible as a smaller give-back from the peak, not
   just as fee noise.

Otherwise the line closes. No parameter may be re-tuned on the forward sample;
the forward lane always runs in a new run directory with `--mark-log --notify`
and a 300-close minimum (PnL > 0, PF ≥ 1.20, no forced closes).

## 5. Result — 2026-12-12: rejected

Ran at 50 bps/side, fee 1.25 %/side, `max_hold_s = 60` against the 30 s
baseline. Summary files:
`output/studies/v9_ratchet_2026-11-21_00_09_costed/summary.json` and
`output/studies/v9_ratchet_2026-11-22_00_09_costed/summary.json`.

Window A — `2026-11-21 00–09`, n = 54:

| variant | PnL SOL | PF | win | p10 | tail40 | trail exits | clipped winners |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **30 s baseline** | **+0.1760** | 2.34 | 59.3 % | −4.3 % | **0.0 %** | — | — |
| 60 s, no trail | +0.2539 | 2.17 | 61.1 % | −9.6 % | 1.8 % | 0 | 0 |
| trail −10 % | +0.1376 | 1.55 | 57.4 % | −10.5 % | 3.7 % | 19 | 7 |
| trail −15 % | +0.2064 | 1.88 | 59.3 % | −7.9 % | 3.7 % | 13 | 4 |
| trail −20 % | +0.2502 | 2.07 | 61.1 % | −10.1 % | 3.7 % | 10 | 3 |
| trail −25 % | +0.2069 | 1.77 | 61.1 % | −10.1 % | 3.7 % | 7 | 1 |
| trail −35 % | +0.1841 | 1.66 | 59.3 % | −10.1 % | 3.7 % | 5 | 1 |
| trail −50 % | +0.1491 | 1.48 | 59.3 % | −12.3 % | 3.7 % | 3 | 1 |

Window B — `2026-11-22 00–09`, n = 40:

| variant | PnL SOL | PF | win | p10 | tail40 | trail exits | clipped winners |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **30 s baseline** | **+0.0996** | 1.44 | 52.5 % | −18.4 % | **0.0 %** | — | — |
| 60 s, no trail | +0.0864 | 1.35 | 55.0 % | −23.4 % | 2.5 % | 0 | 0 |
| trail −10 % | +0.0586 | 1.21 | 50.0 % | −12.5 % | 5.0 % | 16 | 3 |
| trail −15 % | +0.0099 | 1.03 | 50.0 % | −18.9 % | 5.0 % | 12 | 1 |
| trail −20 % | **−0.0184** | 0.95 | 50.0 % | −24.7 % | 5.0 % | 10 | 1 |
| trail −25 % | +0.0098 | 1.03 | 52.5 % | −25.9 % | 5.0 % | 8 | 1 |
| trail −35 % | **−0.0116** | 0.97 | 52.5 % | −33.8 % | 5.0 % | 5 | 1 |
| trail −50 % | **−0.0214** | 0.94 | 52.5 % | −30.9 % | 7.5 % | 3 | 1 |

**Every trail fails the decision rule.**

1. Positive on both windows at 50 bps: only −10 %, −15 % and −25 % qualify, and
   all three are within noise on window B (+0.01 to +0.06). −20 %, −35 % and
   −50 % are outright negative on window B.
2. **`tail40` gets worse on both windows.** The baseline has *zero* ≤ −40 %
   trades; every trail produces 3.7 % (A) to 5.0–7.5 % (B). A trailing exit
   cannot improve a tail that the baseline does not have.
3. Clipped winners rise with tightness (up to 7 on window A at −10 %).
4. Mean peak give-back barely moves (9–14 %), so the trail is not protecting
   gains either.

**Mechanism.** This is the opposite of the hoped-for effect, and the reason is
the print tape, not the rule. On these illiquid tokens the mark *gaps*: the
first boundary that breaches the trail often does so at a −40/−50 % print, and
the ratchet sells exactly there — locking the worst tick. Many of those tokens
partially recover by the 30 s horizon, so the trailing exit turns a survivable
dip into a realized tail loss. The 60 s no-trail extension is likewise not
promotable: +0.078 on window A but −0.013 on window B, i.e. in-sample and
inconsistent — the same "30 s ≈ 60 s" finding as the v9 hard stop.

**Verdict: reject. Do not promote any trail.** The left tail is not separable
by an exit rule on the mark path either. This closes the exit-management line
(fixed stop and ratchet both rejected); the next genuinely different lever is a
different entry edge (see `docs/NEXT_STAGE.md` direction B), not another exit
parameter.

### 5a. Mechanism — the mark whipsaws intra-window

The tally above is not noise; the mark path itself is the reason. At trail
−15 % on the two full windows, the trades the ratchet turns into a ≤ −40 %
loss are trades whose 30 s baseline is a *winner*:

| window | mint | ratchet exit | 30 s baseline | peak |
| --- | --- | ---: | ---: | ---: |
| 11-21 | `DkHsZ1kj…` | **−48 %** @ 15.0 s | **+1 %** | +3 % |
| 11-21 | `ACVkPjBR…` | **−68 %** @ 9.3 s | **+16 %** | +17 % |
| 11-22 | `GY23Cdhs…` | **−47 %** @ 35.6 s | **+6 %** | +8 % |
| 11-22 | `82mseLFa…` | **−52 %** @ 33.6 s | −3 % | +3 % |

On 11-21 the token crashes 50–70 % *inside the 30 s window* and recovers before
the horizon; on 11-22 the crash happens just after 30 s, which the 60 s
`max_hold` reaches but the baseline does not. Either way, an intra-window
trigger sells the low and the horizon exit rides it out. That is also why the
v9 fixed stop failed: the mark gaps, so the first breaching print can be the
whipsaw trough, and the same trades are counted both as "clipped winners" and
as new `tail40` losses.

### 5b. Third window — 2026-12-11 (partial), and why it does not overturn

The full 12-11 `02–11` window used by v9 was not available locally; the replay
server reset on 6 of 10 hours. The four complete hours (`07, 09, 10, 11`), at
50 bps/side, n = 14:

| variant | PnL SOL | PF | win | p10 | tail40 | trail exits | clipped winners |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **30 s baseline** | **+0.0209** | 1.74 | 57 % | −5.3 % | 0.0 % | — | — |
| 60 s, no trail | +0.0103 | 1.19 | 71 % | −16.7 % | 0.0 % | 0 | 0 |
| trail −15 % | +0.0451 | 3.72 | 71 % | −0.7 % | 0.0 % | 3 | 0 |
| trail −10 % | +0.0383 | 2.52 | 71 % | −5.0 % | 0.0 % | 3 | 0 |

Here the ratchet adds no tail and is positive — the two full windows' whipsaws
did not recur in these 14 trades. It does **not** change the decision: n = 14
is too small to promote anything, the other levels are flat-to-worse, and the
pre-registered rule is already failed on the two full windows. It is reported
for honesty: the ratchet is not *uniformly* harmful, it is **unreliable** —
whether it helps or hurts depends on whether the window contains a whipsaw, and
that is not knowable at entry. An effect that flips sign across windows is not
an edge.

## 6. Reproduce

```bash
.venv/bin/python src/v9_ratchet_study.py \
  --sources /mnt/HDD/PumpAPI_Replay_Zst/2026-11-21/{00,01,02,03,04,05,06,07,08,09}.jsonl.zst \
  --trails 0.10,0.15,0.20,0.25,0.35,0.50 \
  --max-hold-s 60 --baseline-horizon-s 30 \
  --entry-slippage-bps 50 --exit-slippage-bps 50 \
  --out output/studies/v9_ratchet_2026-11-21_00_09_costed
```

Repeat with the `2026-11-22` hours for the second window. The numbers and
`summary.json` are the record.
