# Live key custody and host hardening

Scope: how the live taker wallet and its host are protected. This is the
security model for enabling live trading; it is not a strategy change. Live
stays disabled (`LIVE_TRADING_ENABLED=0`) until the canary pre-registration is
followed.

## The key

The private key is the whole risk. A language rewrite does not protect it; the
things that do, in order:

1. **Encrypt it at rest.** Never commit the base58 key; keep it out of `.env`
   as plain text. Store `SOLANA_PRIVATE_KEY_ENC` instead (see `DEPLOY.md`), and
   leave `SOLANA_PRIVATE_KEY` blank. The password is asked for on boot; the key
   exists in plain memory only.
2. **Small hot wallet.** Fund it with the trading float only. Sweep profit to a
   cold wallet. A drained hot wallet is a loss, not a catastrophe.
3. **Prefer it off the host.** The strongest control is a remote signer / MPC
   (e.g. an HSM, KMS, or a signing service) so the raw key never lands on the
   VPS. The encrypted envelope is the practical middle step; a separate signer
   host is the next.
4. **Least privilege.** The bot runs as a dedicated non-login user with no
   sudo. The `.env` is `600`, owned by that user.

`SOLANA_KEY_PASSWORD` exists only for supervised runs with no terminal. Prefer
the interactive prompt; a service that cannot prompt should get the password
from a secret store, not from a world-readable file.

## The host

- SSH: key-only, password auth off, fail2ban.
- Firewall: default-deny inbound, allow only SSH. The bot is outbound-only
  (feed, Jupiter, RPC) and listens on nothing.
- Unattended security upgrades; no services you do not need.
- Keep the live host separate from the research/dev machine (which runs replay
  archives, Telethon sessions and experiment code).
- Dependencies pinned: `uv sync --frozen`.

## What the bot already enforces

These are part of the lane, not advice:

- Double opt-in: `--mode live --execute` **and** `LIVE_TRADING_ENABLED=1`.
- `live_max_notional_sol`, `live_max_daily_loss_sol`, `live_min_sol_reserve`,
  `live_max_fee_sol`.
- `live_mint_allowlist`.
- Wallet-vs-ledger reconciliation (`live_wallet_drift_sol`,
  `live_reconcile_interval_s`) that blocks entries on unexplained drift.
- No blind retry on an ambiguous broadcast (prevents a double buy).
- Control via `kill -USR1` (pause/resume) and Telegram alerts.
- The private key is never logged; `public_key` derives the address without it.

## What Rust would and would not buy

A Rust rewrite is **not** a security control for this bot. The bot is
outbound-only, so memory-safety has almost no remote attack surface to protect,
and Rust does not stop key theft, host compromise or a funds-losing logic bug
(and carries its own `unsafe` and crates.io supply-chain risk). The only place a
small Rust component is a genuine security argument is an **isolated signer** —
a minimal, static, memory-safe process that holds the key and exposes a narrow
"sign this exact transaction" interface, ideally on a different host.
