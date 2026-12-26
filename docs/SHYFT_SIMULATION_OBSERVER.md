# Shyft Transaction Simulation Observer

Optional, read-only measurement layer that sends an already-constructed
unsigned transaction to Shyft's Solana `simulateTransaction` JSON-RPC method
and appends the result to `execution_simulation.jsonl`.

It is **not** a strategy change, a backtester, or an execution path:

- Disabled by default (`SHYFT_SIMULATION_ENABLED=0`).
- Accepts a serialized transaction provided by a caller. It never builds,
  signs, submits, or broadcasts a transaction, and never reads a wallet or
  private key.
- Output is isolated in `execution_simulation.jsonl` and is never read by
  strategy, quote, or PnL code.
- A Shyft simulation runs against the **current** network slot/state available
  when the RPC is called. It does not reconstruct the pool state stored in a
  PumpAPI historical replay archive. A replay observation is historical paper
  measurement; this observer is current-state transaction validation.
- `simulation_requested_ms` / `simulation_completed_ms` bracket the Shyft RPC
  call and `response_latency_ms` measures that RPC round trip. They are **not**
  transaction confirmation, landing, or fill latency.
- `simulation_status == "success"` (`err: null`) only means the current-state
  simulation succeeded. It is not proof that the transaction would land,
  fill, or remain profitable on-chain.

## Shyft documentation discrepancies and the implemented request

The local Shyft reference (`shyft_llms-full.md`, `simulateTransaction`)
contains two documentation inconsistencies:

1. The prose lists "The amount of lamports to airdrop" as a required
   parameter. Neither the cURL example nor the Web3.js
   `connection.simulateTransaction(tx, config)` example sends an airdrop
   amount. They use the standard two-parameter Solana JSON-RPC shape:
   `params: [base64_transaction, config]`. This implementation follows the
   executable examples and standard Solana RPC: there is **no** airdrop or
   lamports field in the request. Tests assert that no `lamports` field is
   sent. If a future Shyft endpoint requires a different parameter, fail the
   request validation and update the design note/tests first.
2. The prose describes `accounts` as a boolean that makes the response
   include inner instructions, which appears to duplicate the
   `innerInstructions` option and conflicts with standard Solana
   `simulateTransaction` configuration where `accounts` selects account data
   (`{ "encoding": ..., "addresses": [...] }`). This implementation omits
   `accounts` unless explicit addresses are configured and then sends the
   standard address object, while requesting inner instructions through
   `innerInstructions: true`.

Endpoint and authentication follow the Shyft examples:
`https://rpc.shyft.to?api_key=<key>`. The key may be supplied as
`SHYFT_API_KEY` or embedded in `SHYFT_RPC_URL`. It is never written into
observations, returned rows, config reprs, or CLI output; error strings are
redacted before appending. `httpx`/`httpcore` loggers are kept at WARNING in
the standalone CLI because they log full URLs at INFO.

## Record schema

Every line in `execution_simulation.jsonl` is one JSON observation with at
least:

- `schema`: `shyft_simulation_observation_v1`
- `observation_id`, `mint`, `side`, `transaction_source`
- `transaction_sha256`, `transaction_bytes`, `metadata`
- `simulation_requested_ms`, `simulation_completed_ms`, `response_latency_ms`
- `latency_scope`: `shyft_rpc_response_only_not_confirmation_or_fill`
- `context_slot`, `context_api_version`
- `simulation_status`, `simulation_error`, `rpc_error`, `http_status`
- `units_consumed`, `simulation_logs`
- `pre_token_balances`, `post_token_balances`
- `inner_instructions`, `accounts`, `replacement_blockhash`,
  `loaded_accounts_data_size`, `return_data`
- `request_config`, `observer_endpoint` (API key stripped)

Statuses distinguish `success`, on-chain program `failed` (`value.err` is
present), `timeout`, `rpc_network_error`, `rpc_http_error`, `rpc_error`
(JSON-RPC error object), `invalid_response`, `observer_error`,
`not_run_queue_full`, `not_run_shutdown`, `interrupted_shutdown`, and
`not_run_cancelled`. `not_run_shutdown` records a queued request that never
started before shutdown; `interrupted_shutdown` records an active observation
whose in-flight RPC was cancelled by shutdown (with its original request
timestamp when available). `not_run_cancelled` is the equivalent terminal
record when a direct caller cancels an active `observe()`. Queue-full and
shutdown rows explicitly record that no completed simulation result exists.

`pre_token_balances` and `post_token_balances` are captured when Shyft
returns them (top-level value, `value.meta`, or result); they are `null` when
the endpoint does not include them. They are not reconstructed or invented.

## Configuration

Environment variables (also parsed by `ShyftSimulationConfig.from_env`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `SHYFT_SIMULATION_ENABLED` | `0` | opt-in switch |
| `SHYFT_RPC_URL` | `https://rpc.shyft.to` | RPC URL, may embed `api_key` |
| `SHYFT_API_KEY` | empty | key if not in the URL |
| `SHYFT_SIMULATION_OUTPUT_PATH` | `<run_dir>/execution_simulation.jsonl` | append-only output |
| `SHYFT_SIMULATION_TIMEOUT_S` | `10` | RPC timeout |
| `SHYFT_SIMULATION_COMMITMENT` | `confirmed` | `processed`, `confirmed`, or `finalized` |
| `SHYFT_SIMULATION_REPLACE_RECENT_BLOCKHASH` | `1` | replace blockhash; conflicts with `sigVerify` |
| `SHYFT_SIMULATION_SIG_VERIFY` | `0` | verify signatures (not used for unsigned paper tx) |
| `SHYFT_SIMULATION_INNER_INSTRUCTIONS` | `1` | request inner instructions |
| `SHYFT_SIMULATION_ACCOUNTS` | empty | comma-separated account addresses to return |
| `SHYFT_SIMULATION_TAKER` | documented canary public address | public taker for the paper entry keyless Jupiter `/order` probe (never a private key) |
| `SHYFT_SIMULATION_PROBE_TIMEOUT_S` | `LANE_QUOTE_TIMEOUT_S` | timeout for that separate Jupiter `/order` fetch |
| `SHYFT_SIMULATION_MIN_CONTEXT_SLOT` | empty | optional minimum slot |
| `SHYFT_SIMULATION_CONCURRENCY` | `1` | bounded worker count |
| `SHYFT_SIMULATION_QUEUE_MAX` | `256` | bounded queue size |
| `SHYFT_SIMULATION_DRAIN_TIMEOUT_S` | `5` | bounded shutdown drain |

Process environment wins over an env-file mapping, matching the rest of the
project.

## Integration boundary and usage

Current paper mode (`quotes.py`) is quote-only: the Jupiter quote response
transaction is rejected and no transaction is built on the primary quote/PnL
path. The stream migrate paper lane therefore has a **separate measurement-only
entry probe** (`paper_bot/shyft_probe.py`) that runs only when
`SHYFT_SIMULATION_ENABLED=1` in paper mode:

1. When a paper entry actually opens after passing its quote guards, the lane
   schedules one background task (bounded backlog, non-blocking).
2. The probe makes a separate keyless `GET /order` request with the exact buy
   amount, the configured/observed slippage tolerance, and only a **public**
   taker address (`SHYFT_SIMULATION_TAKER`, defaulting to the documented public
   canary address). It reads no wallet key and does not change or delay the
   primary quote, fill, guard, sample state, or PnL.
3. If Jupiter returns a non-empty unsigned transaction, the probe passes it to
   `ShyftSimulationObserver.enqueue()` as `jupiter_order_execute`. Quote
   provenance (quoted amounts, router, request id, route plan, timestamps) is
   kept in the observation `metadata` alongside the Jupiter order result.
4. Failures (network, HTTP, no transaction, invalid payload) are counted and
   logged by type/status only; they never raise into the lane. At shutdown the
   probe cancels unfinished fetches and the observer drains its queue inside the
   bounded `SHYFT_SIMULATION_DRAIN_TIMEOUT_S`.

The public canary taker only builds **buy** transactions. Jupiter `/order`
returns `Insufficient funds` for a sell whose taker does not hold the token, so
the probe deliberately does not send arbitrary-mint exit orders; exit
simulation would require a taker that actually holds the position's tokens.
The shared default stays disabled (`SHYFT_SIMULATION_ENABLED=0`); the deployed
`oxfile.toml` app environment sets `SHYFT_SIMULATION_ENABLED=1` and the public
`SHYFT_SIMULATION_TAKER` explicitly for the active paper run only. The Shyft
RPC key/endpoint comes from the host `.env` and is never logged or written to
observations.
The observer still exposes these direct interfaces:

- `ShyftSimulationObserver.observe(request)` for one direct, awaited observation
  (disk persistence still runs on the writer thread).
- `ShyftSimulationObserver.enqueue(request)` for a non-blocking, bounded,
  best-effort measurement call from any execution-aware/paper path.
- A standalone one-transaction CLI for externally supplied unsigned
  transactions:

```bash
PYTHONPATH=src .venv/bin/python -m paper_bot.shyft_simulation \
  --env-file .env \
  --transaction-file paper_tx.b64 \
  --mint <MINT> \
  --side buy \
  --source jupiter_order_execute \
  --metadata-json '{"candidate_id":"example"}' \
  --output output/run/execution_simulation.jsonl
```

`transaction_source` is one of `jupiter_order_execute`,
`pumpapi_local_transaction`, `local_signing_jito_rpcfast_beam`, or `local`.
For paper entry observations the source is `jupiter_order_execute`; the
keyless probe is measurement-only and never feeds strategy or PnL.
The observer only calls `simulateTransaction`; it contains no
`sendTransaction`, signing, wallet, or execution import. The probe only calls
Jupiter `GET /order` and the observer; it also contains no signing, wallet, or
broadcast code and never reads a private key.

Observation IDs are idempotent: existing `observation_id` records are loaded
during startup recovery and duplicate observations are skipped (no second RPC,
no duplicate append). Corrupt or partial JSONL lines are counted in `health()`
and preserved; the file is append-only with `fsync` on every write.

All durable disk work — recovery scanning of the existing JSONL file, record
appends, and `fsync` — runs on a dedicated single-thread writer executor.
`enqueue()` never performs synchronous disk I/O and never awaits recovery or a
write, so slow recovery or slow `fsync` cannot block the caller's trade path or
the asyncio event loop. Queue overflow and shutdown leftovers are serialized
through that same writer thread instead of being written inline. `observe()`
awaits recovery and its append through asyncio futures so the event loop
remains responsive. Recovery reconciles IDs that were reserved by `enqueue()`
while the scan was still running, and the writer skips appending an ID that
recovery already found. Failure to write or start the observer is non-fatal
for callers of `enqueue()`.

The observer has an explicit one-way lifecycle:
`OPEN → CLOSING → CLOSED` (`lifecycle_state`). Active observations (both
direct `observe()` calls and requests already dequeued by a worker) and queued
requests are tracked separately; `shutdown` accounts for both. Once `close()`
transitions to `CLOSING`, new direct `observe()` calls and `enqueue()` calls
are rejected. Bounded shutdown policy:

1. `close(timeout_s)` waits up to the drain timeout (default
   `SHYFT_SIMULATION_DRAIN_TIMEOUT_S`) for all queued and active observations
   to finish.
2. On timeout, active observations are cancelled and written with
   `simulation_status == "interrupted_shutdown"`; queued observations that
   never started are written with `simulation_status == "not_run_shutdown"`.
   `health()` reports `drain_timeout`, `interrupted_shutdown`, and
   `dropped_shutdown` separately.
3. Records already submitted to the writer (including those terminal shutdown
   rows) are flushed through a writer barrier before `close()` returns and the
   observer enters `CLOSED`. Once `CLOSING`/`CLOSED`, the writer executor is
   never recreated; a direct `observe()` racing `close()` is rejected after
   recovery without issuing RPC or reopening the writer. `close()` is
   idempotent and concurrent callers wait for the same closure.
