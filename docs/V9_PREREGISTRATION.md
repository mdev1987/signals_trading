# v9 — hard stop: pre-registration and archive screen

Status: **screen complete, stop not promoted, no v9 lane started.** v8 stays
frozen and keeps running to its 300-close checkpoint. This document exists so
the next person does not re-run the same losing idea, and so any future stop
variant has to beat the same bar.

## 1. Question

Does one post-entry rule — a hard stop on the feed mark — improve the
distribution relative to v8, while keeping v8's entries, gate, size and
horizon?

## 2. The only change under test

| field | value |
| --- | --- |
| trigger | at the 250 ms exit evaluation, `mark / entry - 1 <= -stop_pct` |
| action | sell the full position at that mark, through the normal exit path |
| parameter | `stop_pct`, one value, frozen before any forward run |
| everything else | **identical to v8**: 0.5 SOL first print, 150 ms deadline, `pump-amm`, 30 s horizon, 0.1 SOL, 1.25 %/side, 10 max open |
| observation | `--mark-log` records each position's intrabar min/max return |

A stop is applied **after** the trigger: the mark compares to the raw entry
print, then entry/exit slippage and fees are applied. Costs never move the
trigger.

## 3. Why this rule and not a parameter tweak

In the live v8 paper sample the whole loss was two crash-class trades
(−67.3 %, −86.1 %) worth −0.1545 SOL, while the other 29 trades made
+0.1133 SOL. No pre-entry observable separated those two: same 67.4 SOL
liquidity cluster, same 410.8 SOL mcap, and one of them entered at 0 ms.
A stop is the only lever that addresses that tail without changing which
migrations are entered.

## 4. Data, and what it is not

* The archive days are **in-sample**: the v8 gate was developed on them. This
  screen sizes an effect and rejects an idea; it cannot prove edge.
* The replay is **signal-only**. The archive has no Jupiter quotes, so fills
  are the feed print. Runs are reported at 0 bps and at 50 bps per side; live
  v8 quotes the entry, so 0 bps is optimistic.
* Two disjoint 10-hour windows, 117 entries total:

| window | hours (UTC) | entries | source |
| --- | --- | ---: | --- |
| local | 2026-11-21 00:00–09:59 | 54 | `/mnt/HDD/PumpAPI_Replay_Zst/2026-11-21/00..09` |
| VPS | 2026-12-11 02:00–11:59 | 63 | `replay.pumpapi.io/2026/12/11/02..11` |

Neither window is pooled with the 153-trade frozen v8 sample, the live paper
lane, or each other. The VPS window overlaps the live paper lane in time but
not in membership: the replay has no quote guards, so it enters 63 candidates
where the live lane rejected 26 for missing routes and 39 for impact.

## 5. Screen result — local 10 h

0 bps, 1.25 %/side:

| stop | n | PnL SOL | PF | win | tail40 | crash60 | stopped | clipped winners |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| off | 54 | **+0.2321** | 3.09 | 61.1 % | 0.0 % | 0.0 % | 0 | 0 |
| −15 % | 54 | +0.1049 | 1.47 | 59.3 % | 3.7 % | 1.8 % | 3 | 1 |
| −25 % | 54 | +0.1049 | 1.47 | 59.3 % | 3.7 % | 1.8 % | 3 | 1 |
| −35 % | 54 | +0.0906 | 1.38 | 59.3 % | 5.6 % | 1.8 % | 3 | 1 |
| −40 % | 54 | +0.0906 | 1.38 | 59.3 % | 5.6 % | 1.8 % | 3 | 1 |
| −50 % | 54 | +0.1487 | 1.83 | 59.3 % | 1.8 % | 1.8 % | 1 | 1 |

With 50 bps per side the baseline is +0.1761 (PF 2.34) and every stop variant
is +0.036…+0.094. **The stop is strictly worse here**: it removes 0.08–0.14 SOL
and one stopped trade would have closed a winner.

## 6. Screen result — VPS 10 h

0 bps, 1.25 %/side:

| stop | n | PnL SOL | PF | win | tail40 | crash60 | stopped | clipped winners |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| off | 63 | −0.0117 | 0.97 | 47.6 % | 3.2 % | 3.2 % | 0 | 0 |
| −15 % | 63 | −0.0087 | 0.98 | 46.0 % | 3.2 % | **0.0 %** | 8 | 1 |
| −25 % | 63 | −0.0375 | 0.90 | 46.0 % | 3.2 % | 0.0 % | 6 | 1 |
| −35 % | 63 | +0.0051 | 1.02 | 47.6 % | 3.2 % | 0.0 % | 4 | 0 |
| −40 % | 63 | −0.0253 | 0.93 | 47.6 % | 4.8 % | 1.6 % | 3 | 0 |
| −50 % | 63 | +0.0150 | 1.04 | 47.6 % | 3.2 % | 1.6 % | 2 | 0 |

Every difference is within ±0.03 SOL of a baseline that is itself inside
noise. The −15 % stop does zero `crash60`, but it pays for that by clipping a
winner and stopping 8 of 63 trades; the net is +0.003 SOL. No level is
positive on both windows, and the “best” level moves from −15 % to −50 %
between them — the signature of noise, not of a mechanism.

At 50 bps/side the VPS baseline is **−0.0742 SOL** (PF 0.81); the stops land
between −0.048 and −0.100, so they soften a losing window without making it
profitable. At the 1.985 %/side live-cost shadow the same variants are
−0.139…−0.190 SOL. Cost, not the stop, is the dominant term.

## 7. Decision

**Do not adopt a hard stop. Do not start a v9 forward lane on this evidence.**

* The archive screen cannot distinguish a stop from the fee noise it is
  trying to fix, and on the local window it is clearly harmful.
* Rejecting it here is not proof that stops never work. It means this screen
  cannot justify spending the only clean forward sample on one.
* v8 continues unchanged to its pre-registered 300 closes. The mark-capture
  flag (`--mark-log`) and this harness are the tools for the next hypothesis;
  neither changes entries, exits or PnL.

## 8. What a future stop variant would have to clear

1. State the mechanism the stop exploits, not just “it caps the loss”.
2. Be positive on **both** archive windows at 50 bps/side, and improve
   `tail40` without reducing top-5 PnL by more than its tail saving.
3. Choose exactly one threshold from the screen and freeze it in a new
   pre-registration. Never re-tune on the forward sample.
4. Run in a **new** run directory with `--mark-log --notify`, never pooled with
   v8 or any earlier sample. Decision at 300 closed minimum; promotion only
   with PnL > 0, PF ≥ 1.20 and no forced closes.

Candidates worth screening next with the same harness: a shorter horizon
(15–20 s), a crash-only stop at −40/−50 %, and a volatility-scaled stop. Each
is a separate screen; none may be combined with the others after seeing results.

## 9. Reproduce

Local:

```bash
.venv/bin/python src/v9_stop_study.py \
  --sources /mnt/HDD/PumpAPI_Replay_Zst/2026-11-21/{00,01,02,03,04,05,06,07,08,09}.jsonl.zst \
  --stops 0,0.15,0.25,0.35,0.40,0.50 \
  --entry-slippage-bps 50 --exit-slippage-bps 50 --shadow-fee 0.01985 \
  --out output/studies/v9_local_2026-11-21_00_09_costed
```

VPS (script copied outside the checkout; the lane’s tree stays clean):

```bash
mkdir -p ~/v9_replay/20261211 && cd ~/v9_replay/20261211
for h in 02 03 04 05 06 07 08 09 10 11; do
  curl -fsSL --retry 3 -o "$h.jsonl.zst" \
    "https://replay.pumpapi.io/2026/12/11/$h.jsonl.zst"
done
cd ~/v9_replay
PYTHONPATH=$HOME/Programming/signals_trading/src \
  $HOME/Programming/signals_trading/.venv/bin/python v9_stop_study.py \
  --sources 20261211/{02,03,04,05,06,07,08,09,10,11}.jsonl.zst \
  --stops 0,0.15,0.25,0.35,0.40,0.50 \
  --out ~/v9_replay/out_20261211_02_11
```

The archived hours are deleted after the screen; the numbers above and
`summary.json` are the record.
