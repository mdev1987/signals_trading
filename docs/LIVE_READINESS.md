# Live readiness — audit and what was fixed

Status: **paper lane running, live still disabled** (`LIVE_TRADING_ENABLED=0`,
no `--mode live` anywhere deployed). This document is the audit behind "is the
bot ready to go live?" and the changes made because of it. It is not a strategy
variant; the paper sample is unaffected.

Scope: the execution path, the failure handling, the live caps and the entry
guards. The strategy itself is frozen in
[`DIRECTENTRY_PREREGISTRATION.md`](DIRECTENTRY_PREREGISTRATION.md) and the live
contract in [`V8_LIVE_CANARY_PREREGISTRATION.md`](V8_LIVE_CANARY_PREREGISTRATION.md).

## 1. Verdict

| area | state |
|---|---|
| entry/exit quote failures | **handled** (retry, record, skip; no exception escapes) |
| unhandled errors / task exceptions | **none** in 47 h of the running sample |
| Telegram loss | best-effort, retried, never blocks the lane |
| feed disconnects | reconnected automatically (9 in the sample) |
| live size vs cap | **broken before this pass** — `notional 0.2` vs default cap `0.02` would reject every entry |
| impact guard on live | **wrong input** — Jupiter `priceImpact` is provably not an impact on fresh pump-amm mints |
| stuck live exit | silent before this pass; now one operator alert |
| live failure handling | **normalized 2026-12-16** — execution, metadata, RPC, journal and task failures become stable `live_*` reasons or fail-closed skips; no uncaught task exceptions |
| key at rest | **migrated 2026-12-16** — encrypted envelope active, plaintext removed from `.env` (`600`), password held off-host |

Live is **ready at the mechanical level** after this pass. Two things still
gate a real launch: the pre-registration decision on the impact guard (§4) and
key/host custody ([`KEY_CUSTODY.md`](KEY_CUSTODY.md)).

## 2. What the running sample actually says about quote errors

`stream_migrate_v8_directentry_20261213`, first 21 h, 187 closed trades:

| counter | value | reading |
|---|---|---|
| entry quote attempts | 246 | 190 usable, **56 failed** |
| failure reason | `quote_not_ready: inputMint or outputMint is not a valid token mint` | Jupiter has not indexed the mint yet |
| recovery | every one of the 56 traded | the 400 ms retry inside the 5 s window found the route |
| exit quotes | 187 / 187 ok | no exit was ever unquoted |
| roundtrip sell quotes | 187 / 187 ok, recovery ratio median 0.992 | the token is sellable at the same size |
| log levels | 0 `ERROR`, 381 `WARNING` (188 metadata, 177 quote-not-ready, 9 feed, 6 Telegram) | no crash, no lost task |

So "no quote found" is **expected and absorbed** on a fresh migration: the
lane logs a warning, retries, and either fills or closes the entry window. It
never raises. The live path uses the same loop and retries only
`quote_not_ready`; every other order error is terminal for that candidate and
is recorded as a skip, never a retry (a retry could double-buy).

Metadata: 188 warnings "Jupiter metadata failed (unknown_decimals); using
pump.fun's 6 decimals". Migrated pump tokens are 6-decimal by construction, and
the lane trades `pump-amm` only, so the fallback is correct here.

## 3. The impact field is not an impact

For the same 0.2 SOL order, the paper quote row carries both numbers:

| field | value |
|---|---|
| Jupiter `priceImpact` | **median −62 %**, p10 −100 %, min −100 % |
| direct pump-amm model | **median +0.21 %**, max 0.26 % |
| route price vs pool spot (`aggregator_edge_pct`) | **−0.27 %** (aggregator is *cheaper* than the pool) |

A route cannot price 0.27 % better than the pool spot and have a −62 % impact.
The field is wrong, not the route: the aggregator's `outAmount` and price are
consistent with the pool, only `priceImpact` is impossible. Same on the frozen
0.1 SOL sample (median −25.4 %, p10 −100 %), so this is not a 0.2 SOL artifact.

Consequences:

* **Paper (v8-directentry)**: the `--entry-impact-fallback` flag exists for
  exactly this. 128 of 187 entries (68 %) were admitted through the fallback,
  i.e. on the direct model, not on the aggregator number.
* **Live (v3/canary guard)**: the fallback is deliberately paper-only, so live
  filters on `priceImpact`. It still trades — the frozen 0.1 SOL sample took
  179 of 375 quoted candidates — but it is selecting on a field that carries no
  economic meaning. The guard it was supposed to be is the **price gap**
  (effective quote price vs the feed print, 3 %), which is real and already
  computed for both modes.

## 4. The live guard decision (pre-registration, not a retune)

`--entry-impact-source` now exists:

| value | behaviour |
|---|---|
| `aggregator` (default, canary) | current v3 rule: reject `priceImpact` ≤ −25 % or missing |
| `price` | **live only**: drop the `priceImpact` check and guard on the price gap against the feed print (and the slippage ladder) |

`price` is the economically correct guard (it measures what the sample
measured). **Resolved 2026-12-14, before any fill:** the canary now pins
`price` — `docs/V8_LIVE_CANARY_PREREGISTRATION.md` §2a. Basis: on the 213
directentry closes the aggregator field is present on 25, mostly negative when
present, a 10/15/25 % ceiling blocked **0**, and the AMM-exact impact of the
same orders is **0.21 % median** (0.39 % max). No live trade existed when the
pin changed, so this is the pre-first-trade contract, not a retune. The
direct-AMM alternative was rejected: the live path executes the aggregator
order and carries no reserve snapshot to gate on.

Paper ignores `price` (it logs a warning) so one shared `.env` cannot silently
change a paper sample.

## 5. Fixed in this pass

1. **Live size vs cap** — `main` already refused `notional > live cap`; the
   message now says why ("live would reject every entry with live_notional_cap").
   `.env.example` carries live caps sized for a 0.2 SOL stake:
   `LANE_LIVE_MAX_NOTIONAL_SOL=0.25`, reserve 1.0, daily loss 1.0, fee 0.01.
2. **Impact provenance is recorded** — each trade row now carries
   `entry_impact_pct` (as reported) and `entry_impact_fallback` (true when the
   paper guard admitted the route on the direct model). The pre-registration
   asks for the fallback vs guarded cohort; until now it had to be
   reconstructed offline from `quotes.jsonl` (joining on `mint` + `entry_ts`).
3. **Stuck live exit alerts** — an exit is retried every `live_close_retry_s`
   while the position stays on the book. After `live_exit_alert_attempts`
   (default 12 ≈ 1 min past the horizon) one Telegram alert fires per position;
   the retries continue and PnL is unaffected.
4. `.env.example` gained `LANE_ENTRY_IMPACT_SOURCE` and the live block,
   pinned by `test_oxfile_lane.py`.

Not changed: entry logic, exit logic, costs, the canary preset, the paper
sample, `LIVE_TRADING_ENABLED`.

## 6. Before a real live launch

- [x] **Key at rest (2026-12-16).** `.env` is `600`; `SOLANA_PRIVATE_KEY` is
      blank and `SOLANA_PRIVATE_KEY_ENC` holds the PBKDF2 + Fernet envelope for
      wallet `Ev4xcDiihHtLYwn72EncrKVAfwubHTsJqEFGcS53pZBY`. The decryption
      password is **not** stored on the host (held by the operator); a scan
      found no other plaintext copy. See [`KEY_CUSTODY.md`](KEY_CUSTODY.md).
- [ ] **Host and operator.** Dedicated non-login user with no sudo, SSH
      key-only, firewall default-deny, unattended upgrades, `uv sync --frozen`.
      For a supervised live boot without a TTY, deliver `SOLANA_KEY_PASSWORD`
      from a secret store/launcher, never from the same `.env` as the envelope.
- [ ] **Wallet.** Small hot wallet; sweep profit; `live_min_sol_reserve` sized
      for gas + ATA rent (0.2 SOL/position locks ~0.002).
- [ ] **Pre-register** the live variant you intend (size 0.2, `max_open`,
      impact source). The canary is 0.1 SOL, `max_open 1`, `price` (price-gap
      guard only, §2a).
- [ ] **Round-trip measurement.** Paper books the feed print; live books the
      aggregator fill. The paper side now records a shadow quote PnL per trade
      (`docs/QUOTE_PNL.md`: median mark −1.0 return point, 30 % of trades
      overstated). The remaining residual — quote vs actual fill — still needs
      a funded round trip and is blocked while signing stays off.
- [ ] **Watch the tail, not the rate.** 3 trades ≤ −65 % (−0.43 SOL at 0.2)
      produced most of the current drawdown. The daily loss cap must be able to
      absorb several of those, or it stops entries after one bad cluster.

## 7. Live failure normalization (2026-12-16)

This pass made the live path absorb the failures the paper path already
absorbs. It changes no strategy key, no size, no guard and no sample.

**Executor (`paper_bot/execution.py`).** Every live operation now leaves as a
`LiveExecutionError` with a stable `live_*` reason:

- malformed `LIVE_HTTP_TIMEOUT_S` / `LIVE_HTTP_RETRIES` / fee values are rejected
  at configuration time (including NaN/inf) instead of failing later in a quote;
- an encrypted-key unlock failure (wrong password, missing terminal, missing
  crypto dependency or any unexpected backend error) becomes
  `live_key_unlock_failed`, never a traceback;
- token metadata errors (`unknown_decimals`, metadata HTTP errors) become
  `live_metadata_failed`, not a bare `QuoteError`;
- non-object HTTP/JSON payloads, malformed balances, token-account lists,
  signature statuses and transaction records become explicit
  `live_order_json`, `live_execute_json`, `live_rpc_json`,
  `live_rpc_balance`, `live_rpc_token_balance` or `unknown` states;
- unexpected transport exceptions are normalized to network reasons;
- a pre-broadcast journal failure is `live_journal_failed` and **never**
  broadcasts; an unexpected exception after the broadcast starts is treated as
  ambiguous and reconciled;
- a confirmed fill keeps its fill even if the fee lookup or confirmed-journal
  write fails;
- fee, rent and ATA-close economics are best-effort and cannot turn a confirmed
  trade into a crash.

**Lane (`stream_migrate_lane.py`).** The live tasks cannot leak an exception or
strand accounting:

- `_quoted_open_live`, `_execute_live_prepared`, `_close_live`, `_reclaim_live`,
  `_reconcile_wallet`, `_refresh_live_balance`, `_attach_fee`, `_open_live` and
  every tracked task callback catch unexpected errors, log them and fail closed;
- a malformed entry guard or persisted exit amount becomes a stable skip
  (`entry_quote_invalid`, `live_exit_bad_amount`) and leaves the position on the
  book rather than killing the task;
- an unbookable confirmed entry blocks entries (`live_entry_record_failed`); an
  unbookable confirmed exit blocks retries (`unresolved_live_exit_record`);
  ambiguous broadcasts keep the `unresolved_*` block and are never retried;
- a failed state/summary write in the tick loop or shutdown is logged, not fatal;
  shutdown still drains tasks, closes the executor and releases the run lock;
- startup failures (balance read, intent recovery, state write, notifier) exit
  with one clean `SystemExit` message instead of a traceback.

Verified with mocked execution only: **1,172 tests passed, 111 subtests
passed**. No key was read, no transaction was signed or broadcast, and
`LIVE_TRADING_ENABLED` remains `0`.
