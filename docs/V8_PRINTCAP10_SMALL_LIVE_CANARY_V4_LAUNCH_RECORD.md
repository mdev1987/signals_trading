# v8-printcap10 small live canary v4 — launch record

Status: **pre-launch record captured 2026-12-24 01:28 UTC**, immediately
before applying and starting
`stream-migrate-canary-printcap10-small-v4` after explicit operator approval.
The frozen rules remain those in
[`V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V4.md`](V8_PRINTCAP10_SMALL_LIVE_CANARY_PREREGISTRATION_V4.md)
and were not changed by this launch.

## Pre-launch checks

- Code deployed at `6ddbbe5` (`main`), full pytest suite passed on the VPS
  (`355 passed, 33 subtests passed`).
- `oxmgr validate oxfile.canary.printcap10.small.v4.toml` passed.
- New app name: `stream-migrate-canary-printcap10-small-v4`.
- New run directory
  `output/live/stream_migrate_v8_printcap10_canary02_small_v4` was absent
  (fresh).
- Earlier live apps `stream-migrate-canary`,
  `stream-migrate-canary-printcap10` and
  `stream-migrate-canary-printcap10-small` were stopped.
- No `stream_migrate_lane`, `stream-migrate` or `paper_bot` process was
  running; the paper lane was stopped on this host.
- Paper `.env` had `LIVE_TRADING_ENABLED=0`.
- Canary key password file was a regular `0600` file owned by `mdev`; the
  encrypted envelope decrypted successfully and matched canary wallet
  `8tyAik6H5Xa8EKxf6xm1Lf6wpDzFa8WjQkUjr6zQ1tuc`.
- On-chain canary wallet balance: `0.327576746 SOL` (`327576746` lamports).
- Frozen v3 run directory
  `output/live/stream_migrate_v8_printcap10_canary02_small_v3` remained on
  record and was not reused.

## Paper comparator recorded before launch

Paper run `stream_migrate_v8_printcap10_20261218` (`summary.json`, last
updated `2026-12-23T09:03:21.377Z`, stopped):

| metric | value |
|---|---:|
| closed | `488` |
| open / pending | `0 / 0` |
| realised PnL | `+7.159113949306759 SOL` |
| balance | `17.159113949306757 SOL` |
| win rate | `0.7807377049180327` |
| profit factor | `2.671997008364291` |
| feed health | `healthy` |

This comparator is recorded only; the paper lane and live v4 canary are never
pooled, and the paper lane must stay stopped while the canary runs on this
host.

## Operator approval

The operator explicitly approved: "Yes — launch v4 now" for
`stream-migrate-canary-printcap10-small-v4` at `0.04 SOL` notional in the new
v4 run directory. This approval does not authorise any rule change, a new run
directory, or the `0.1 SOL` `canary-v8-printcap10` preset.
