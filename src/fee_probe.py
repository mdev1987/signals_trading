"""One-shot round-trip probe: what does a real fill actually cost?

Read-only by default. The probe answers the one question paper cannot: how far
an *executed* swap lands from the quote it was built on, and therefore how much
of the deployed 1.25 %/side broker overlay is real cost rather than buffer.

Modes
-----
``--quote-only`` (default)
    Build a real Jupiter order for both legs and report the round trip the
    quotes imply. No private key, no signature, no broadcast.

``--execute``
    Buy ``--notional-sol`` of ``--mint``, then immediately sell exactly the
    filled token amount. Records executed-vs-quoted for each leg. Requires
    ``LIVE_TRADING_ENABLED=1`` and ``SOLANA_PRIVATE_KEY`` in the environment;
    fails closed without them. Exactly one buy and one sell per invocation —
    there is no loop, no retry ladder beyond the executor's own, and no
    Telegram, store or lane state is touched.

Why the size matters
--------------------
A priority fee is fixed in SOL, so as a percentage it scales with 1/notional.
Probing at 0.02 SOL would inflate it five-fold relative to the lane's 0.1 SOL
and measure an artefact. The default is therefore the lane's own size.

The key is read from the environment only, never from argv: a flag would put
secret material in ``ps`` output and shell history.

Usage::

    env PYTHONPATH=src .venv/bin/python src/fee_probe.py --mint <MINT>

    env PYTHONPATH=src LIVE_TRADING_ENABLED=1 .venv/bin/python src/fee_probe.py \\
        --mint <MINT> --execute --i-accept-the-loss
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from paper_bot.execution import LiveSolanaExecutor, live_config_from_env
from paper_bot.live import _load_env
from paper_bot.models import WSOL_MINT
from paper_bot.paths import env_file
from paper_bot.quotes import JupiterQuoteProvider, QuoteError

LAMPORTS_PER_SOL = 1_000_000_000
DEFAULT_NOTIONAL_SOL = 0.1
# A probe is a measurement, not a position. Anything above this is a trade and
# needs its own pre-registration.
HARD_MAX_NOTIONAL_SOL = 0.2
DEFAULT_SLIPPAGE_BPS = 50
# A pool far thinner than the lane's population measures the wrong thing. The
# lane's median entry impact is ~1.5 %, so 5 % is already generous.
MAX_REPRESENTATIVE_IMPACT_PCT = 5.0
# The deployed broker overlay, both sides, in basis points.
DEPLOYED_OVERLAY_ROUND_TRIP_BPS = 250.0


def deviation_bps(
    actual: int | float | None, reference: int | float | None
) -> float | None:
    """Signed distance of ``actual`` from ``reference``, in basis points.

    Negative means the outcome was worse than the reference. ``None`` when
    either side is missing, so an absent quote or executed amount never
    masquerades as a perfect fill.
    """
    if actual is None or reference is None:
        return None
    if not reference or float(reference) <= 0:
        return None
    return (float(actual) / float(reference) - 1.0) * 10_000.0


def round_trip_bps(
    sol_in_lamports: int | None, sol_out_lamports: int | None
) -> float | None:
    """Cost of a completed round trip, in bps of the SOL put in."""
    return deviation_bps(sol_out_lamports, sol_in_lamports)


def _positive_int(payload: dict[str, Any], key: str) -> int | None:
    value = payload.get(key)
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed > 0 else None


def executed_amounts(
    fill: Any,
) -> tuple[int, int | None, int, int | None]:
    """``(quoted_out, executed_out, quoted_in, executed_in)`` for a live fill.

    ``totalOutputAmount`` / ``totalInputAmount`` are what the wallet actually
    received/paid, after any fee collected in that mint. The route's
    ``outputAmountResult`` / ``inputAmountResult`` exclude those fees and must
    not be used as the executed wallet amount. Missing executed fields stay
    ``None`` instead of falling back to the quote, which would report a
    perfect fill that was never confirmed.
    """
    raw = getattr(getattr(fill, "quote", None), "raw", None) or {}
    if not isinstance(raw, dict):
        raw = {}
    order = _order_payload(fill.quote)
    result = raw.get("execute")
    if not isinstance(result, dict):
        result = {}
    quoted_out = _positive_int(order, "outAmount") or 0
    quoted_in = _positive_int(order, "inAmount") or 0
    executed_out = _positive_int(result, "totalOutputAmount")
    executed_in = _positive_int(result, "totalInputAmount")
    return quoted_out, executed_out, quoted_in, executed_in


def probe_environment(path: Path | None = None) -> dict[str, str]:
    """Environment for the probe: the real environment wins over ``.env``.

    ``.env`` is the documented home for ``SOLANA_PRIVATE_KEY``, but it is also
    the file the paper lane reads. If ``LIVE_TRADING_ENABLED`` were taken from
    it, a lane that had that flag set for some other reason would silently arm
    this probe, so the switch is never inherited from the file.
    """
    merged = dict(os.environ)
    for key, value in _load_env(path or env_file()).items():
        if key == "LIVE_TRADING_ENABLED":
            continue
        merged.setdefault(key, value)
    return merged


def _order_payload(payload: Any) -> dict[str, Any]:
    """The raw ``/order`` body, whichever shape the caller produced.

    Paper quotes keep the order body directly in ``raw``; live fills keep it
    under ``raw['prepared']``. Older fixtures may still use ``raw['order']``.
    """
    raw = getattr(payload, "raw", None) or {}
    if not isinstance(raw, dict):
        return {}
    for key in ("order", "prepared"):
        order = raw.get(key)
        if isinstance(order, dict):
            return order
    return raw


def fee_fields(payload: Any) -> dict[str, Any]:
    """Fee and sponsorship fields, which decide whether a quote is measurable.

    A quote where ``signatureFeePayer`` differs from ``taker`` is gasless: the
    signature and priority fees were paid by Jupiter's sponsor wallet or by an
    RFQ market maker. The round trip it implies is then *not* the cost of a
    self-paid swap, and treating it as one understates the real cost.
    """
    order = _order_payload(payload)
    taker = order.get("taker")
    payer = order.get("signatureFeePayer")
    platform = order.get("platformFee")
    return {
        "fee_bps": order.get("feeBps"),
        "platform_fee_bps": (
            platform.get("feeBps") if isinstance(platform, dict) else None
        ),
        "taker": taker,
        "signature_fee_payer": payer,
        "gasless": bool(payer) and payer != taker,
        "priority_fee_lamports": order.get("prioritizationFeeLamports"),
        "signature_fee_lamports": order.get("signatureFeeLamports"),
        "rent_fee_lamports": order.get("rentFeeLamports"),
        "other_amount_threshold": order.get("otherAmountThreshold"),
    }


def _leg(payload: Any) -> dict[str, Any]:
    """Compact a :class:`FillQuote` down to the fields worth keeping."""
    return {
        "in_amount": payload.in_amount,
        "out_amount": payload.out_amount,
        "price_sol": payload.price_sol,
        "price_impact_pct": payload.price_impact_pct,
        "router": payload.router,
        "request_id": payload.request_id,
        "slippage_bps": payload.slippage_bps,
        "latency_ms": payload.latency_ms,
        "quoted_at_ms": payload.quoted_at_ms,
        **fee_fields(payload),
    }


def _filled_leg(fill: Any) -> dict[str, Any]:
    """A live fill, with the quoted amounts it actually beat or missed."""
    quoted_out, executed_out, quoted_in, executed_in = executed_amounts(fill)
    return {
        **_leg(fill.quote),
        "signature": fill.signature,
        "tokens": fill.size,
        "value_sol": fill.value_sol,
        "quoted_out": quoted_out,
        "executed_out": executed_out,
        "quoted_in": quoted_in,
        "executed_in": executed_in,
        "executed_amounts_missing": (
            executed_out is None or executed_in is None
        ),
        "fill_vs_quote_bps": deviation_bps(executed_out, quoted_out),
    }


def validate(
    *,
    mint: str,
    notional_sol: float,
    execute: bool,
    accepted: bool,
) -> None:
    """Refuse the invocation before any network call if it cannot be trusted."""
    if not mint or not mint.strip():
        raise ValueError("--mint is required")
    if mint.strip() == WSOL_MINT:
        raise ValueError("--mint must be a token, not wrapped SOL")
    if notional_sol <= 0:
        raise ValueError("--notional-sol must be positive")
    if notional_sol > HARD_MAX_NOTIONAL_SOL:
        raise ValueError(
            f"--notional-sol {notional_sol} exceeds the probe cap of "
            f"{HARD_MAX_NOTIONAL_SOL} SOL"
        )
    if execute and not accepted:
        raise ValueError("--execute also requires --i-accept-the-loss")


async def quote_only(
    mint: str, notional_sol: float, slippage_bps: int
) -> dict[str, Any]:
    """Quote both legs. Spends nothing and needs no key."""
    provider = JupiterQuoteProvider(
        api_key=probe_environment().get("JUPITER_API_KEY") or None,
        slippage_bps=slippage_bps,
    )
    try:
        entry = await provider.entry_quote(mint, notional_sol, None)
        decimals = await provider.metadata.decimals(mint)
        tokens = entry.out_amount / (10**decimals)
        exit_quote = await provider.exit_quote(mint, tokens, None)
    finally:
        await provider.close()

    trip = round_trip_bps(entry.in_amount, exit_quote.out_amount)
    return {
        "mode": "quote_only",
        "mint": mint,
        "notional_sol": notional_sol,
        "slippage_bps": slippage_bps,
        "entry": _leg(entry),
        "exit": _leg(exit_quote),
        "quote_implied_round_trip_bps": trip,
        "unmodeled_round_trip_bps": None,
        "open_position": None,
    }


async def execute(
    mint: str, notional_sol: float, slippage_bps: int
) -> dict[str, Any]:
    """Buy, then sell the exact filled amount. One shot, no loop."""
    config = live_config_from_env(
        probe_environment(),
        enabled=True,
        slippage_bps=slippage_bps,
        max_notional_sol=notional_sol,
    )
    if not config.enabled:
        raise RuntimeError(
            "refusing to sign: LIVE_TRADING_ENABLED=1 is required in addition "
            "to --execute"
        )
    if not config.private_key:
        raise RuntimeError("refusing to sign: SOLANA_PRIVATE_KEY is not set")

    executor = LiveSolanaExecutor(config)
    record: dict[str, Any] = {
        "mode": "execute",
        "mint": mint,
        "notional_sol": notional_sol,
        "slippage_bps": slippage_bps,
        "entry": None,
        "exit": None,
        "quote_implied_round_trip_bps": None,
        "unmodeled_round_trip_bps": None,
        "open_position": None,
    }
    try:
        buy = await executor.buy(mint, notional_sol)
        record["entry"] = _filled_leg(buy)
        # Sell on the same client. Reconnecting between the legs would widen
        # the window in which the price can move against an open position.
        try:
            sell = await executor.sell(mint, buy.size)
        except Exception as exc:  # noqa: BLE001 - the bag matters more
            # A half round trip leaves a real position. Never swallow this.
            record["open_position"] = {
                "mint": mint,
                "tokens": buy.size,
                "entry_signature": buy.signature,
                "error": f"{type(exc).__name__}: {exc}",
            }
            return record
        record["exit"] = _filled_leg(sell)
    finally:
        await executor.close()

    entry_leg = record["entry"]
    exit_leg = record["exit"]
    record["quote_implied_round_trip_bps"] = round_trip_bps(
        entry_leg["quoted_in"], exit_leg["quoted_out"]
    )
    entry_gap = entry_leg["fill_vs_quote_bps"]
    exit_gap = exit_leg["fill_vs_quote_bps"]
    if (
        entry_gap is not None
        and exit_gap is not None
        and not entry_leg.get("executed_amounts_missing")
        and not exit_leg.get("executed_amounts_missing")
    ):
        record["unmodeled_round_trip_bps"] = entry_gap + exit_gap
    else:
        # A partial sum would understate the gap while still looking like a
        # measured round trip; leave it unmeasured and say why.
        record["unmodeled_round_trip_bps"] = None
    return record


def render(record: dict[str, Any]) -> str:
    """Human summary. Deliberately shows the reference it is comparing to."""
    lines = [
        f"# Fee probe: {record['mint']}",
        "",
        f"- mode: **{record['mode']}**",
        f"- notional: **{record['notional_sol']} SOL**",
        f"- slippage tolerance: **{record['slippage_bps']} bps**",
    ]
    open_position = record.get("open_position")
    if open_position:
        lines += [
            "",
            "## !! POSITION LEFT OPEN !!",
            "",
            f"- mint: `{open_position['mint']}`",
            f"- tokens: **{open_position['tokens']}**",
            f"- entry signature: `{open_position['entry_signature']}`",
            f"- sell failed: {open_position['error']}",
            "",
            "Sell this amount before doing anything else.",
        ]
        return "\n".join(lines)

    for name in ("entry", "exit"):
        leg = record.get(name)
        if not leg:
            continue
        lines += [
            "",
            f"## {name}",
            "",
            f"- quote: {leg['in_amount']} in -> {leg['out_amount']} out",
            f"- price impact: {leg['price_impact_pct']} %",
            f"- router: `{leg['router']}` at {leg['slippage_bps']} bps",
            f"- latency: {leg['latency_ms']} ms",
        ]
        if leg.get("fee_bps") is not None:
            lines.append(
                f"- fee: {leg['fee_bps']} bps "
                f"(platform {leg.get('platform_fee_bps')} bps)"
            )
        if leg.get("gasless"):
            lines += [
                f"- **GASLESS**: fees paid by "
                f"`{leg.get('signature_fee_payer')}`, not the taker",
            ]
        if leg.get("executed_amounts_missing") or leg.get("executed_out") is None:
            if record["mode"] == "execute":
                lines.append(
                    f"- executed amounts missing from /execute ({name}); "
                    "fill vs quote not measured"
                )
        else:
            lines.append(
                f"- executed: {leg.get('executed_in')} in -> "
                f"{leg['executed_out']} out"
            )
            if leg.get("fill_vs_quote_bps") is not None:
                lines.append(
                    f"- fill vs quote: **{leg['fill_vs_quote_bps']:+.1f} bps**"
                )
            else:
                lines.append(
                    "- fill vs quote: not measured (missing quoted output)"
                )

    gasless = [
        name for name in ("entry", "exit") if (record.get(name) or {}).get(
            "gasless"
        )
    ]
    if gasless:
        lines += [
            "",
            "> **Not a valid cost measurement.** "
            f"{' and '.join(gasless)} routed gasless, so the signature and "
            "priority fees were paid by Jupiter or an RFQ market maker. "
            "Re-run until the route is self-paid, or subtract the sponsored "
            "fees before comparing against the deployed overlay.",
        ]

    trip = record.get("quote_implied_round_trip_bps")
    if trip is not None:
        lines += ["", "## Round trip", "", f"- quoted: **{trip:+.1f} bps**"]
    unmodeled = record.get("unmodeled_round_trip_bps")
    if unmodeled is not None and not gasless:
        covered = DEPLOYED_OVERLAY_ROUND_TRIP_BPS + unmodeled
        verdict = (
            "overlay is conservative"
            if covered > 0
            else "overlay is too small"
        )
        lines += [
            f"- executed-vs-quote, both legs: **{unmodeled:+.1f} bps**",
            f"- deployed overlay: {DEPLOYED_OVERLAY_ROUND_TRIP_BPS:+.0f} bps",
            f"- overlay minus measured: **{covered:+.1f} bps** ({verdict})",
        ]
    elif unmodeled is not None:
        # A gasless leg paid no signature or priority fee, so the gap it shows
        # is not a cost the lane would ever pay.
        lines.append(
            f"- executed-vs-quote, both legs: **{unmodeled:+.1f} bps** "
            "(gasless, not comparable to the overlay)"
        )
    elif record["mode"] == "quote_only":
        lines += [
            "",
            "_Quote-only: the executed-vs-quote term is not measured. "
            "Re-run with `--execute` for it._",
        ]
    elif record["mode"] == "execute":
        lines += [
            "",
            "_Executed amounts were missing from /execute, so the "
            "executed-vs-quote term is not measured._",
        ]
    return "\n".join(lines)


def write_record(record: dict[str, Any], out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = out_dir / f"probe_{stamp}.json"
    path.write_text(
        json.dumps(record, indent=2, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="One-shot round-trip cost probe (read-only by default)."
    )
    parser.add_argument("--mint", required=True)
    parser.add_argument(
        "--notional-sol", type=float, default=DEFAULT_NOTIONAL_SOL
    )
    parser.add_argument("--slippage-bps", type=int, default=DEFAULT_SLIPPAGE_BPS)
    parser.add_argument(
        "--execute",
        action="store_true",
        help="actually sign and broadcast one buy and one sell",
    )
    parser.add_argument("--i-accept-the-loss", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--out-dir", type=Path, default=Path("output/fee_probe"))
    args = parser.parse_args(argv)

    try:
        validate(
            mint=args.mint,
            notional_sol=args.notional_sol,
            execute=args.execute,
            accepted=args.i_accept_the_loss,
        )
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

    if args.execute:
        print(
            "!! EXECUTING: this will sign and broadcast one buy and one sell",
            file=sys.stderr,
        )

    runner = execute if args.execute else quote_only
    try:
        record = asyncio.run(
            runner(args.mint.strip(), args.notional_sol, args.slippage_bps)
        )
    except (QuoteError, RuntimeError, ValueError) as exc:
        print(f"probe failed: {exc}", file=sys.stderr)
        if "SOLANA_PRIVATE_KEY" in str(exc):
            print(
                "hint: put SOLANA_PRIVATE_KEY=... in .env, or export it",
                file=sys.stderr,
            )
        return 1

    record["ts_utc"] = datetime.now(UTC).isoformat()
    path = write_record(record, args.out_dir)
    if args.json:
        print(json.dumps(record, indent=2, sort_keys=True, default=str))
    else:
        print(render(record))
    print(f"\nwrote {path}")
    return 2 if record.get("open_position") else 0


if __name__ == "__main__":
    raise SystemExit(main())
