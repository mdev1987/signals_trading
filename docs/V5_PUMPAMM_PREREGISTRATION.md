# v5 pre-registration — pump-amm only

Status: **pre-registered 2026-12-04, not yet started.** Committed before the
first v5 trade. Once a trade exists, none of the numbers below may be edited; a
change is a new pre-registration and a new run directory.

This is a **new, separate paper sample**. It is never pooled with frozen v4, the
two v4 forward samples, v3/v2/v1, the archive study or the live canary.

## Hypothesis

v4's paper edge was concentrated in the `pump-amm` venue:

| venue | trades | PnL | PF | wins |
|---|---:|---:|---:|---:|
| `pump-amm` | 240 | **+1.7849 SOL** | 2.20 | 66.2 % |
| `meteora-damm-v2` | 66 | +0.2922 SOL | 1.38 | 59.1 % |

The Meteora contribution is small and has now inverted. The current Meteora
flow is dominated by a clone farm with an identical fingerprint
(`quoteInPool = 60.748259999 SOL`, `marketCapSol = 1800`):

- frozen v4: 32 trades at mcap 1800, **+0.4994 SOL**, 78 % wins;
- second forward run (2026-12-04): **5 such trades, −0.2189 SOL, 1 win** (the
  other 4 lost, including a −100 % sell into `5.18e-11`). That run finished
  **8 trades, −0.2225 SOL**; its 3 `pump-amm` trades were −0.0036 SOL.

So v5 keeps **every v4 rule** and removes the Meteora venue.

## Frozen rule

| item | value |
|---|---|
| signal | `action == "migrate"`, `quoteMint == WSOL` |
| gate | `quoteInPool >= 30 SOL` at the migrate event |
| venue | **`pool == "pump-amm"` only** |
| entry | first `buy` within 5 s, notional `>= 0.01 SOL`, entry = that print (PIT) |
| quote | Jupiter entry quote required; v3 guards: impact ceiling 25 %, price gap 3× |
| exit | last print at/before `entry + 30 s`, freshness 60 s, stale = −100 % write-off |
| size | 0.1 SOL paper notional |
| costs | 1.25 %/side |
| limits | `max_open 10`, CabalSpy sampled out |
| mode | paper only |

## Why this is not a retune of v4

- No threshold, entry timing, horizon, size, fee, guard or exit changes.
- One venue is removed; v4 stays frozen at 306 trades / +2.0771 SOL and is never
  extended or pooled.
- The choice uses only v4's own per-venue split and the observed clone collapse.
  It is a **regime response**, not a claim that a new edge has been found.

## Pre-registered checkpoint

- **300 closed trades.** Descriptive reads are allowed; no decision before 300.
- **Promote rule:** PnL > 0, PF ≥ 1.20, `tail40` ≤ 12 %, zero forced closes.
- **Fail rule:** if the rule misses, stop, write a `NOTE.md`, keep the sample
  unpooled and do not extend it.
- The 300 trades must be reached in the same run directory; no restarts into a
  fresh directory mid-sample.

## Known risks, stated before the run

- Dropping Meteora gives up +0.2922 SOL of frozen v4 PnL and any future Meteora
  recovery.
- Recent **pump-amm** was also negative on the executable path: run A
  −0.1647 SOL (73 trades), run B −0.0168 SOL (2 trades). This variant is
  damage control, not a proven positive edge.
- The 5-hour replay showed pump-amm at +1.0715 SOL, but **+0.9719 SOL is one
  stale-print artifact** (`14Vt4eAF`, quote/feed = 65×, rejected by the v3 gap
  guard); ex-artifact it is about +0.10 SOL.

## Sample discipline

- Run directory: `output/paper/stream_migrate_v5_pumpamm_20261204`
- Deployed command: `oxfile.toml` → `--allowed-pools pump-amm`
- Never pooled with any other sample.
- Paper only: no private key is read and nothing is signed or broadcast.
