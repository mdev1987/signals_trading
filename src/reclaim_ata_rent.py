"""Reclaim the rent locked by empty SPL token accounts.

Jupiter swaps leave the token account open after a full sell, so every mint a
lane touches locks 0.00203928 SOL. This script derives each associated token
account, checks it is empty, and (only with ``--execute``) sends a
``CloseAccount`` transaction that returns the rent to the owner.

Default is **dry run**: it derives ATAs and prints the plan without signing or
touching the network. ``--execute`` requires ``SOLANA_PRIVATE_KEY`` and
``SOLANA_RPC_URL``. It never sells or moves tokens; ``CloseAccount`` fails on a
non-zero balance.

Examples::

    env PYTHONPATH=src .venv/bin/python src/reclaim_ata_rent.py \\
        --run-dir output/paper/stream_migrate_v8_firstprint05_20261206

    env PYTHONPATH=src .venv/bin/python src/reclaim_ata_rent.py \\
        --run-dir output/paper/stream_migrate_v8_firstprint05_20261206 --execute
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from rent_reclaim import ATA_RENT_SOL, plan_reclaim

DEFAULT_ENV_FILE = Path(".env")
# The preflight rejects a close for an account that does not exist. Those are
# already closed (or were never created) and are not failures.
_ABSENT_MARKERS = (
    "could not find account",
    "account not found",
    "accountnotfound",
    "invalid param",
)


def read_env(path: Path) -> dict[str, str]:
    """Minimal ``.env`` reader: ``KEY=VALUE``, quotes stripped, env wins."""
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            if key.startswith("export "):
                key = key[len("export ") :].strip()
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
                value = value[1:-1]
            env[key] = value
    env.update(os.environ)
    return env


def collect_mints(run_dirs: list[Path], explicit: list[str]) -> list[str]:
    mints = list(explicit)
    for run_dir in run_dirs:
        path = run_dir / "trades.jsonl"
        if not path.exists():
            continue
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            mint = row.get("mint")
            if mint:
                mints.append(str(mint))
    return mints


def _owner(env: dict[str, str], explicit: str | None) -> Any:
    from solders.keypair import Keypair
    from solders.pubkey import Pubkey

    if explicit:
        return Pubkey.from_string(explicit)
    raw = (env.get("SOLANA_PRIVATE_KEY") or "").strip()
    if not raw:
        raise SystemExit(
            "SOLANA_PRIVATE_KEY is empty; pass --owner for a dry run or set the key"
        )
    try:
        return Keypair.from_base58_string(raw).pubkey()
    except Exception as exc:  # never echo the key
        raise SystemExit(
            f"SOLANA_PRIVATE_KEY is not a base58 keypair ({type(exc).__name__})"
        ) from exc


def _print_plan(plan: dict[str, Any], *, execute: bool) -> None:
    mode = "EXECUTE" if execute else "DRY RUN"
    print(f"rent reclaim — {mode}")
    print(f"owner                 : {plan['owner']}")
    print(
        f"mints                 : {plan['mints']} unique"
        + (
            f" ({len(plan['duplicates'])} duplicate)"
            if plan["duplicates"]
            else ""
        )
    )
    print(f"ATA rent each         : {plan['ata_rent_sol_each']:.8f} SOL")
    print(f"max refund            : {plan['max_refund_sol']:.4f} SOL")
    for item in plan["items"]:
        print(f"  {item['mint']}  ->  {item['ata']}")
    if not execute:
        print(
            "\nNo transaction was signed or sent. Re-run with --execute to "
            "close these accounts."
        )


def _absent(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _ABSENT_MARKERS)


async def _execute(
    plan: dict[str, Any],
    *,
    env: dict[str, str],
    rpc_url: str | None,
    pace_s: float,
    timeout_s: float,
    limit: int | None,
) -> int:
    from paper_bot.execution import (
        LiveExecutionConfig,
        LiveExecutionError,
        LiveSolanaExecutor,
    )

    config = LiveExecutionConfig(
        enabled=False,
        private_key=(env.get("SOLANA_PRIVATE_KEY") or "").strip(),
        rpc_url=(rpc_url or env.get("SOLANA_RPC_URL") or "").strip(),
        timeout_s=timeout_s,
    )
    if not config.private_key or not config.rpc_url:
        print(
            "execute mode needs SOLANA_PRIVATE_KEY and SOLANA_RPC_URL",
            file=sys.stderr,
        )
        return 2

    items = plan["items"][:limit] if limit else plan["items"]
    closed: list[dict[str, str]] = []
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    executor = LiveSolanaExecutor(config)
    try:
        for item in items:
            mint = item["mint"]
            try:
                balance = await executor.token_balance_raw(mint)
            except LiveExecutionError as exc:
                failed.append({"mint": mint, "reason": exc.reason})
                continue
            if balance > 0:
                skipped.append({"mint": mint, "reason": "not_empty"})
                continue
            try:
                signature = await executor.close_token_account(mint)
            except LiveExecutionError as exc:
                if _absent(exc):
                    skipped.append({"mint": mint, "reason": "already_closed"})
                else:
                    failed.append({"mint": mint, "reason": exc.reason})
            else:
                closed.append({"mint": mint, "signature": signature})
            if pace_s > 0:
                await asyncio.sleep(pace_s)
    finally:
        await executor.close()

    print(f"\nclosed {len(closed)} | skipped {len(skipped)} | failed {len(failed)}")
    for row in closed:
        print(f"  closed  {row['mint']}  sig={row['signature']}")
    for row in skipped:
        print(f"  skipped {row['mint']}  ({row['reason']})")
    for row in failed:
        print(f"  FAILED  {row['mint']}  ({row['reason']})")
    print(f"rent reclaimed        : {len(closed) * ATA_RENT_SOL:.4f} SOL")
    return 0 if not failed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run-dir",
        type=Path,
        action="append",
        default=[],
        help="Read mints from <run-dir>/trades.jsonl. Repeatable.",
    )
    parser.add_argument(
        "--mint",
        action="append",
        default=[],
        help="Reclaim one mint. Repeatable.",
    )
    parser.add_argument(
        "--owner",
        default=None,
        help="Owner pubkey. Defaults to the key in SOLANA_PRIVATE_KEY.",
    )
    parser.add_argument(
        "--env-file", type=Path, default=DEFAULT_ENV_FILE
    )
    parser.add_argument("--rpc-url", default=None)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="Sign and broadcast the close transactions (default: dry run).",
    )
    parser.add_argument("--pace-s", type=float, default=0.5)
    parser.add_argument("--timeout-s", type=float, default=20.0)
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    env = read_env(args.env_file)
    mints = collect_mints(args.run_dir, args.mint)
    if not mints:
        print("no mints: pass --run-dir or --mint", file=sys.stderr)
        return 2
    owner = _owner(env, args.owner)
    plan = plan_reclaim(owner, mints)

    if args.json:
        print(json.dumps(plan, indent=2))
        if not args.execute:
            return 0
    else:
        _print_plan(plan, execute=args.execute)

    if not args.execute:
        return 0
    return asyncio.run(
        _execute(
            plan,
            env=env,
            rpc_url=args.rpc_url,
            pace_s=args.pace_s,
            timeout_s=args.timeout_s,
            limit=args.limit,
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
