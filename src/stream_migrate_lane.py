"""Paper-only stream migrate lane with a PIT filter recorder.

Signal
    A PumpAPI ``migrate`` event (pump.fun bonding curve -> AMM pool) whose
    ``quoteInPool`` is at least ``--min-liquidity-sol``.

Entry
    The first ``buy`` print for that mint inside ``--entry-window-ms`` with a
    canonical notional of at least ``--min-notional-sol``. Entry price is that
    print's ``priceSol``. This mirrors ``docs/STREAM_MIGRATE_LANE.md``.

Exit
    ``--horizon-s`` after entry, at the last print at or before the deadline.
    If the last print is older than ``--freshness-ms`` the remainder is a
    -100 % write-off, exactly like the exit study.

Costs
    ``--fee`` per side (default 1.25 %) and ``--notional-sol`` (default 0.1).
    ``pnl = notional * ((1 + ret) * (1 - fee) / (1 + fee) - 1)``, the same
    formula as ``exit_policy_study.net``.

The lane never signs or broadcasts and refuses any mode other than ``paper``.
RugCheck, Helius and CabalSpy snapshots are recorded for migrations before the
liquidity gate; they are research data, never entry gates. The APIs are too
slow (2-4 s) to gate a 60 s entry, which is why the lane trades the stream gate
alone and records the rest.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import logging
import os
import random
import signal
import sys
import time
from collections import defaultdict, deque
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable

import httpx
import websockets

from paper_bot.notifier import TelegramReporter
from paper_bot.quotes import JupiterQuoteProvider

try:  # the repo already depends on orjson; keep a stdlib fallback for tests
    import orjson

    def _loads(payload: bytes | str) -> Any:
        return orjson.loads(payload)

    def _dumps(value: Any) -> str:
        return orjson.dumps(value).decode("utf-8")

except ImportError:  # pragma: no cover - exercised only without orjson

    def _loads(payload: bytes | str) -> Any:
        return json.loads(payload)

    def _dumps(value: Any) -> str:
        return json.dumps(value, separators=(",", ":"), default=str)

WSOL_MINT = "So11111111111111111111111111111111111111112"
DEFAULT_URL = "wss://stream.pumpapi.io/"
DEFAULT_POOLS = frozenset({"meteora-damm-v2", "pump-amm"})
RETURN_CAP = 9.99
MAX_PRINT_HISTORY = 240

LOGGER = logging.getLogger("stream_migrate")


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------
def to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if result != result or result in (float("inf"), float("-inf")):
        return None
    return result


def canonical_notional_sol(event: dict[str, Any]) -> float | None:
    """SOL notional of one trade, using the project's canonical rule.

    ``quoteAmount`` is in the event's quote mint. SOL-quoted events scale 1:1;
    a non-SOL quote is converted with ``quotePriceSol``. Falling back to
    ``tokenAmount * priceSol`` matches ``paper_bot.models``.
    """
    quote_amount = to_float(event.get("quoteAmount"))
    quote_mint = event.get("quoteMint")
    quote_price = to_float(event.get("quotePriceSol"))
    if quote_amount is not None and quote_amount > 0:
        if quote_mint == WSOL_MINT:
            return quote_amount
        if quote_price is not None and quote_price > 0:
            return quote_amount * quote_price
    token_amount = to_float(event.get("tokenAmount"))
    price_sol = to_float(event.get("priceSol"))
    if token_amount and price_sol:
        return token_amount * price_sol
    return None


def trade_return(
    entry_px: float,
    exit_px: float | None,
    *,
    fee: float,
    notional_sol: float,
) -> tuple[float, float]:
    """Return ``(return_fraction, pnl_sol)`` for one closed trade.

    ``exit_px is None`` is a write-off: the trade returns -1 and loses the
    whole notional. The return is capped at +999 %, like the exit study.
    """
    if entry_px <= 0:
        raise ValueError("entry_px must be positive")
    if exit_px is None or exit_px <= 0:
        return -1.0, -notional_sol
    ret = min(exit_px / entry_px - 1.0, RETURN_CAP)
    pnl = notional_sol * ((1.0 + ret) * (1.0 - fee) / (1.0 + fee) - 1.0)
    return ret, pnl


def is_liquidity_candidate(
    liquidity_sol: float | None,
    pool: str | None,
    *,
    min_liquidity_sol: float,
    allowed_pools: Iterable[str] = DEFAULT_POOLS,
    quote_mint: str | None = None,
) -> bool:
    if quote_mint is not None and quote_mint != WSOL_MINT:
        return False
    return (
        liquidity_sol is not None
        and liquidity_sol >= min_liquidity_sol
        and (pool or "") in allowed_pools
    )


def pick_exit_price(
    prints: Iterable[tuple[int, float]],
    deadline_ms: int,
    *,
    freshness_ms: int,
) -> float | None:
    """Last print at/before the deadline, or ``None`` if it is too stale."""
    best: tuple[int, float] | None = None
    for ts, px in prints:
        if ts <= deadline_ms and (best is None or ts >= best[0]):
            best = (ts, px)
    if best is None or deadline_ms - best[0] > freshness_ms:
        return None
    return best[1]


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class LaneConfig:
    run_dir: Path
    url: str = DEFAULT_URL
    min_liquidity_sol: float = 30.0
    horizon_ms: int = 60_000
    freshness_ms: int = 60_000
    entry_window_ms: int = 5_000
    min_notional_sol: float = 0.01
    notional_sol: float = 0.1
    starting_sol: float = 10.0
    fee: float = 0.0125
    max_open: int = 10
    max_seconds: float = 0.0
    record_filters: bool = True
    record_min_liquidity_sol: float = 0.0
    # CabalSpy bills 10 credits per token call. Sample it to stretch a limited
    # key; RugCheck and Helius are always recorded when the recorder runs.
    cabalspy_sample: float = 1.0
    filter_concurrency: int = 4
    filter_timeout_s: float = 12.0
    allowed_pools: frozenset[str] = DEFAULT_POOLS
    tick_ms: int = 250
    # Jupiter route checks. ``quote_checks`` exercises the exact buy/sell
    # endpoints live trading uses; ``entry_quote_required`` turns a missing
    # entry route into a skipped trade instead of a paper-only fill.
    quote_checks: bool = False
    entry_quote_required: bool = False
    quote_slippage_bps: int = 50
    quote_max_slippage_bps: int = 1000
    quote_timeout_s: float = 8.0
    # v3 live-parity guards. 0 disables each guard, which is the v2 behaviour.
    # Reject a buy route whose own impact estimate is economically void, or one
    # that prices a different market from the feed print we signalled.
    max_entry_price_impact_pct: float = 0.0
    max_entry_price_gap: float = 0.0
    # Telegram lifecycle notifications (start/pause/open/close/stop).
    notify: bool = False


@dataclass(slots=True)
class PendingEntry:
    mint: str
    trigger_ts: int
    expires_ts: int
    liquidity_sol: float
    pool: str
    mcap_sol: float | None
    quote_mint: str = ""


@dataclass(slots=True)
class Position:
    mint: str
    trigger_ts: int
    entry_ts: int
    entry_px: float
    notional_sol: float
    liquidity_sol: float
    pool: str
    mcap_sol: float | None
    delay_ms: int
    last_px: float
    last_ts: int
    quote_mint: str = ""
    entry_out_amount: int | None = None


_DIVIDER = "━━━━━━━━━━━━━━━━━━━━"
_REASON_LABELS = {
    "horizon": ("⏰", "Horizon mark"),
    "write_off": ("⚠️", "Stale mark · write-off"),
    "resume_expired": ("♻️", "Resumed · window expired"),
    "shutdown": ("🔌", "Shutdown"),
}


def _pct(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:+.{digits}f}%"


def _rate(value: float | None, digits: int = 1) -> str:
    if value is None:
        return "n/a"
    return f"{value * 100:.{digits}f}%"


def _price(value: float | None) -> str:
    if value is None:
        return "n/a"
    if value != 0 and abs(value) < 1e-4:
        return f"{value:.4e}"
    return f"{value:.8f}".rstrip("0").rstrip(".")


def _mint_short(mint: str) -> str:
    return f"{mint[:6]}…{mint[-4:]}" if len(mint) > 12 else mint


def _utc(ms: int) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(ms / 1000))


def _duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    if minutes:
        return f"{minutes}m {secs:02d}s"
    return f"{secs}s"


def _quote_status(row: dict[str, Any] | None) -> str:
    if row is None:
        return "➖ not recorded"
    if row.get("ok"):
        parts = ["✅ routed"]
        if row.get("ms") is not None:
            parts.append(f"{row['ms']:.0f} ms")
        if row.get("router"):
            parts.append(str(row["router"]))
        if row.get("slippage_bps") is not None:
            parts.append(f"{row['slippage_bps']} bps")
        if row.get("price_impact_pct") is not None:
            parts.append(f"impact {row['price_impact_pct']:+.2f}%")
        return " · ".join(parts)
    return f"❌ failed · `{row.get('error')}`"


def _balance_line(before: float | None, after: float | None) -> str:
    if before is None or after is None:
        return ""
    return f"💳 **Balance** · `{before:.4f} → {after:.4f} SOL`"


def format_open_message(
    position: Position,
    quote_row: dict[str, Any] | None,
    *,
    open_count: int,
    max_open: int,
    balance_before: float | None = None,
    balance_after: float | None = None,
) -> str:
    lines = [
        "🟢 **POSITION OPENED**",
        _DIVIDER,
        f"🪙 **Token** · `{_mint_short(position.mint)}`",
        f"🏊 **Pool** · `{position.pool}`",
        f"💧 **Liquidity** · `{position.liquidity_sol:.1f} SOL`",
        "",
        f"💵 **Entry** · `{_price(position.entry_px)} SOL`",
        f"⏱️ **Entry delay** · `{position.delay_ms} ms`",
        f"📦 **Size** · `{position.notional_sol:g} SOL`",
        f"💱 **Buy quote** · {_quote_status(quote_row)}",
        _balance_line(balance_before, balance_after),
        _DIVIDER,
        f"📊 **Open positions** · `{open_count}/{max_open}`",
        f"🕒 **Opened** · `{_utc(position.entry_ts)}`",
        f"🔗 [Solscan](https://solscan.io/token/{position.mint})",
    ]
    return "\n".join(line for line in lines if line)


def format_close_message(
    trade: dict[str, Any],
    *,
    stats: dict[str, Any],
    open_count: int,
    balance_before: float | None = None,
    balance_after: float | None = None,
) -> str:
    pnl = float(trade["pnl_sol"])
    won = pnl > 0
    icon = "🟢" if won else "🔴"
    reason_icon, reason_label = _REASON_LABELS.get(
        str(trade["exit_reason"]), ("ℹ️", str(trade["exit_reason"]))
    )
    hold_s = (trade["exit_ts"] - trade["entry_ts"]) / 1000
    lines = [
        f"{icon} **POSITION CLOSED** · {reason_icon} {reason_label}",
        _DIVIDER,
        f"🪙 **Token** · `{_mint_short(trade['mint'])}`",
        f"🏊 **Pool** · `{trade.get('pool', 'n/a')}`",
        f"💧 **Liquidity** · `{trade['liquidity_sol']:.1f} SOL`",
        "",
        f"{'📈' if won else '📉'} **Return** · `{_pct(trade['return_pct'])}`",
        f"💰 **PnL** · `{pnl:+.4f} SOL`",
        _balance_line(balance_before, balance_after),
        f"⏱️ **Hold** · `{_duration(hold_s)}`",
        _DIVIDER,
        f"📊 **Session** · `{stats['closed']} trades · "
        f"{stats['pnl_sol']:+.4f} SOL`",
        f"🎯 **Win rate** · `{_rate(stats['win_rate'])}` · "
        f"**Median** `{_pct(stats.get('median_return'))}`",
        f"📂 **Open positions** · `{open_count}`",
        f"🔗 [Solscan](https://solscan.io/token/{trade['mint']})",
    ]
    return "\n".join(line for line in lines if line)


# ---------------------------------------------------------------------------
# Filter recorder
# ---------------------------------------------------------------------------
class FilterRecorder:
    """PIT snapshot of RugCheck, Helius and CabalSpy for one migration.

    Runs off the critical path, never gates an entry, and records an error
    string per source instead of failing the lane.
    """

    def __init__(self, config: LaneConfig, env: dict[str, str]) -> None:
        self.config = config
        self.env = env
        self.semaphore = asyncio.Semaphore(max(1, config.filter_concurrency))
        self.path = config.run_dir / "filters.jsonl"
        self.client = httpx.AsyncClient(
            timeout=httpx.Timeout(config.filter_timeout_s)
        )
        self.tasks: set[asyncio.Task[None]] = set()
        self.credits_spent = 0.0
        self.cabalspy_calls = 0

    def schedule(
        self,
        mint: str,
        trigger_ts: int,
        liquidity_sol: float,
        pool: str,
        quote_mint: str | None = None,
    ) -> None:
        if len(self.tasks) >= 256:
            LOGGER.warning("filter recorder backlog full; dropping %s", mint)
            return
        task = asyncio.create_task(
            self._run(mint, trigger_ts, liquidity_sol, pool, quote_mint)
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _run(
        self,
        mint: str,
        trigger_ts: int,
        liquidity_sol: float,
        pool: str,
        quote_mint: str | None = None,
    ) -> None:
        async with self.semaphore:
            started = time.monotonic()
            record_cabal = (
                self.config.cabalspy_sample >= 1.0
                or random.random() < self.config.cabalspy_sample
            )
            cab_coro = (
                self._cabalspy(mint) if record_cabal else _sampled_out()
            )
            rug, hel, cab = await asyncio.gather(
                self._rugcheck(mint),
                self._helius(mint),
                cab_coro,
                return_exceptions=True,
            )
            row = {
                "mint": mint,
                "trigger_ts": trigger_ts,
                "liquidity_sol": liquidity_sol,
                "pool": pool,
                "quote_mint": quote_mint,
                "recorded_at": int(time.time() * 1000),
                "total_ms": round((time.monotonic() - started) * 1000, 1),
                "rugcheck": _result(rug),
                "helius": _result(hel),
                "cabalspy": _result(cab),
            }
            self._append(row)

    def _append(self, row: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(_dumps(row) + "\n")

    async def _rugcheck(self, mint: str) -> dict[str, Any]:
        key = self.env.get("RUG_CHECK_API_KEY", "")
        started = time.monotonic()
        response = await self.client.get(
            f"https://api.rugcheck.xyz/v1/tokens/{mint}/report",
            headers={"X-API-KEY": key, "Accept": "application/json"},
        )
        response.raise_for_status()
        data = response.json()
        holders = data.get("topHolders") or []
        pcts = [to_float(h.get("pct")) for h in holders if isinstance(h, dict)]
        pcts = [p for p in pcts if p is not None]
        risks = data.get("risks") or []
        return {
            "ms": round((time.monotonic() - started) * 1000, 1),
            "score": data.get("score"),
            "score_normalised": data.get("score_normalised"),
            "lp_locked_pct": data.get("lpLockedPct"),
            "total_holders": data.get("totalHolders"),
            "top_holder_pct": pcts[0] if pcts else None,
            "top10_holder_pct": round(sum(pcts[:10]), 4) if pcts else None,
            "risk_levels": [r.get("level") for r in risks if isinstance(r, dict)],
            "risk_names": [r.get("name") for r in risks if isinstance(r, dict)],
        }

    async def _helius(self, mint: str) -> dict[str, Any]:
        key = self.env.get("HELIUS_API_KEY", "")
        started = time.monotonic()
        response = await self.client.post(
            f"https://mainnet.helius-rpc.com/?api-key={key}",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "getAsset",
                "params": {"id": mint},
            },
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("error"):
            raise RuntimeError(str(payload["error"]))
        data = payload.get("result") or {}
        info = data.get("token_info") or {}
        metadata = (data.get("content") or {}).get("metadata") or {}
        return {
            "ms": round((time.monotonic() - started) * 1000, 1),
            "mutable": data.get("mutable"),
            "burnt": data.get("burnt"),
            "authorities": data.get("authorities"),
            "mint_authority": info.get("mint_authority"),
            "freeze_authority": info.get("freeze_authority"),
            "supply": info.get("supply"),
            "decimals": info.get("decimals"),
            "symbol": metadata.get("symbol"),
            "name": metadata.get("name"),
        }

    async def _cabalspy(self, mint: str) -> dict[str, Any]:
        key = self.env.get("CABALSPY_API_KEY", "")
        started = time.monotonic()
        response = await self.client.get(
            "https://api.cabalspy.xyz/v1/tokens/stats",
            params={"blockchain": "solana", "mint": mint, "api_key": key},
            headers={"Accept": "application/json"},
        )
        response.raise_for_status()
        credits = to_float(response.headers.get("x-credits-charged"))
        if credits is not None:
            self.credits_spent += credits
            self.cabalspy_calls += 1
        payload = response.json()
        data = payload.get("data") or {}
        holders = data.get("total_holders") or {}
        holdings = data.get("total_holdings") or {}
        stats = data.get("total_statistics") or {}
        traders = data.get("traders") or []
        types: dict[str, int] = defaultdict(int)
        for trader in traders:
            profile = trader.get("profile") or {}
            types[str(profile.get("type") or "unknown")] += 1
        return {
            "ms": round((time.monotonic() - started) * 1000, 1),
            "kol_count": holders.get("kol_count"),
            "smart_count": holders.get("smart_count"),
            "whale_count": holders.get("whale_count"),
            "still_holding_count": holders.get("still_holding_count"),
            "supply_pct": holdings.get("supply_pct"),
            "net_flow": stats.get("net_flow"),
            "buying_pressure": stats.get("buying_pressure"),
            "trader_count": len(traders),
            "trader_types": dict(types),
            "market_cap": (data.get("token") or {}).get("market_cap"),
            "credits": credits,
        }

    async def aclose(self) -> None:
        if self.tasks:
            for task in list(self.tasks):
                task.cancel()
            await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.client.aclose()


def _result(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseException):
        return {"error": f"{type(value).__name__}: {value}"}
    return value


async def _sampled_out() -> dict[str, Any]:
    """Placeholder for a CabalSpy call skipped by sampling."""
    return {"skipped": "sampled_out"}


# ---------------------------------------------------------------------------
# Lane
# ---------------------------------------------------------------------------
class StreamMigrateLane:
    def __init__(self, config: LaneConfig, env: dict[str, str]) -> None:
        self.config = config
        self.env = env
        self.pending: dict[str, PendingEntry] = {}
        self.positions: dict[str, Position] = {}
        self.prints: dict[str, deque[tuple[int, float]]] = defaultdict(
            lambda: deque(maxlen=MAX_PRINT_HISTORY)
        )
        self.trades: list[dict[str, Any]] = []
        self.seen_trades: set[tuple[str, int]] = set()
        self.skips: dict[str, int] = defaultdict(int)
        self.recorder = (
            FilterRecorder(config, env) if config.record_filters else None
        )
        self.notifier = (
            TelegramReporter.from_env(
                env, commands=False, daily_summary=False
            )
            if config.notify
            else None
        )
        self.quotes = (
            JupiterQuoteProvider(
                api_key=env.get("JUPITER_API_KEY") or None,
                timeout_s=config.quote_timeout_s,
                slippage_bps=config.quote_slippage_bps,
                max_slippage_bps=config.quote_max_slippage_bps,
            )
            if config.quote_checks
            else None
        )
        self.quote_tasks: set[asyncio.Task[None]] = set()
        self.quote_inflight: set[str] = set()
        self.quote_last_attempt: dict[str, int] = {}
        self.quote_errors: dict[str, int] = defaultdict(int)
        self.quote_ok: dict[str, int] = defaultdict(int)
        self.paused = False
        self._stop = asyncio.Event()
        self._stop_reason = "signal"
        self._notifier_ready = False
        self._started_mono = time.monotonic()
        self._tick_task: asyncio.Task[None] | None = None
        self._stats_dirty = True
        self._last_summary = 0.0
        self._started_at = int(time.time() * 1000)

    # -- persistence ------------------------------------------------------
    @property
    def state_path(self) -> Path:
        return self.config.run_dir / "state.json"

    @property
    def trades_path(self) -> Path:
        return self.config.run_dir / "trades.jsonl"

    @property
    def summary_path(self) -> Path:
        return self.config.run_dir / "summary.json"

    @property
    def quotes_path(self) -> Path:
        return self.config.run_dir / "quotes.jsonl"

    def load_state(self, now_ms: int | None = None) -> None:
        self.config.run_dir.mkdir(parents=True, exist_ok=True)
        if self.trades_path.exists():
            with self.trades_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        trade = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    self.trades.append(trade)
                    self.seen_trades.add(
                        (trade.get("mint", ""), int(trade.get("entry_ts", 0)))
                    )
        if self.quotes_path.exists():
            with self.quotes_path.open("r", encoding="utf-8") as handle:
                for line in handle:
                    try:
                        row = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    kind = row.get("kind")
                    if kind not in ("entry", "roundtrip", "exit"):
                        continue
                    if row.get("ok"):
                        self.quote_ok[kind] += 1
                    else:
                        self.quote_errors[kind] += 1
        if not self.state_path.exists():
            return
        try:
            payload = json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            LOGGER.warning("state.json unreadable, starting fresh: %s", exc)
            return
        now = int(time.time() * 1000) if now_ms is None else now_ms
        for raw in payload.get("positions", []):
            try:
                position = Position(**raw)
            except TypeError:
                continue
            self.positions[position.mint] = position
            self.prints[position.mint].append(
                (position.last_ts, position.last_px)
            )
            if position.entry_ts + self.config.horizon_ms <= now:
                # A restarted process cannot replay the missed window; close at
                # the last known print, or write off if it is stale.
                deadline = position.entry_ts + self.config.horizon_ms
                exit_px = pick_exit_price(
                    self.prints[position.mint],
                    deadline,
                    freshness_ms=self.config.freshness_ms,
                )
                self._close(position, exit_px, deadline, "resume_expired")
        LOGGER.info(
            "resumed %d open positions, %d closed trades",
            len(self.positions),
            len(self.trades),
        )

    def persist_state(self) -> None:
        payload = {
            "version": 1,
            "updated_at": int(time.time() * 1000),
            "config": {
                "min_liquidity_sol": self.config.min_liquidity_sol,
                "horizon_ms": self.config.horizon_ms,
                "freshness_ms": self.config.freshness_ms,
                "entry_window_ms": self.config.entry_window_ms,
                "min_notional_sol": self.config.min_notional_sol,
                "notional_sol": self.config.notional_sol,
                "fee": self.config.fee,
            },
            "positions": [asdict(p) for p in self.positions.values()],
            "stats": self.stats(),
        }
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(_dumps(payload), encoding="utf-8")
        tmp.replace(self.state_path)

    def _append_trade(self, trade: dict[str, Any]) -> None:
        key = (trade["mint"], int(trade["entry_ts"]))
        if key in self.seen_trades:
            return
        self.seen_trades.add(key)
        self.trades.append(trade)
        self.config.run_dir.mkdir(parents=True, exist_ok=True)
        with self.trades_path.open("a", encoding="utf-8") as handle:
            handle.write(_dumps(trade) + "\n")

    # -- event handling ---------------------------------------------------
    def handle_raw(self, raw: bytes | str) -> None:
        try:
            event = _loads(raw)
        except Exception:
            return
        if not isinstance(event, dict):
            return
        action = event.get("action")
        if action == "migrate":
            self._on_migrate(event)
        elif action in ("buy", "sell"):
            self._on_trade(event)

    def _on_migrate(self, event: dict[str, Any]) -> None:
        mint = event.get("mint")
        trigger_ts = event.get("timestamp")
        if not mint or not isinstance(trigger_ts, int):
            return
        liquidity = to_float(event.get("quoteInPool"))
        pool = str(event.get("pool") or "")
        quote_mint = event.get("quoteMint")
        mcap = to_float(event.get("marketCapSol"))

        if (
            self.recorder is not None
            and liquidity is not None
            and liquidity >= self.config.record_min_liquidity_sol
        ):
            self.recorder.schedule(
                mint, trigger_ts, liquidity, pool, quote_mint
            )

        if self.paused:
            self.skips["paused"] += 1
            return

        # The study only priced WSOL-quoted migrations; a non-WSOL
        # ``quoteInPool`` is not a SOL amount and must never pass the gate.
        if quote_mint != WSOL_MINT:
            self.skips["non_wsol_quote"] += 1
            return
        if not is_liquidity_candidate(
            liquidity,
            pool,
            min_liquidity_sol=self.config.min_liquidity_sol,
            allowed_pools=self.config.allowed_pools,
            quote_mint=quote_mint,
        ):
            self.skips["liquidity_or_pool"] += 1
            return
        if mint in self.positions or mint in self.pending:
            self.skips["already_open"] += 1
            return
        if len(self.positions) + len(self.pending) >= self.config.max_open:
            self.skips["max_open"] += 1
            return

        pending = PendingEntry(
            mint=mint,
            trigger_ts=trigger_ts,
            expires_ts=trigger_ts + self.config.entry_window_ms,
            liquidity_sol=liquidity,
            pool=pool,
            mcap_sol=mcap,
            quote_mint=str(quote_mint),
        )
        self.pending[mint] = pending

    def _on_trade(self, event: dict[str, Any]) -> None:
        mint = event.get("mint")
        ts = event.get("timestamp")
        px = to_float(event.get("priceSol"))
        if not mint or not isinstance(ts, int) or px is None or px <= 0:
            return

        position = self.positions.get(mint)
        if position is not None:
            # Only open positions need a print history; keeping one deque per
            # mint in the whole firehose would leak memory.
            self.prints[mint].append((ts, px))
            if ts >= position.last_ts:
                position.last_px = px
                position.last_ts = ts

        if event.get("action") != "buy":
            return
        notional = canonical_notional_sol(event)
        if notional is None:
            return
        pending = self.pending.get(mint)
        if pending is None:
            return
        if ts > pending.expires_ts:
            self._expire(pending)
            return
        if notional >= self.config.min_notional_sol:
            if self.quotes is not None and self.config.entry_quote_required:
                self._begin_quoted_open(pending, ts, px)
            else:
                self._open(pending, ts, px)

    def _begin_quoted_open(
        self,
        pending: PendingEntry,
        entry_ts: int,
        entry_px: float,
    ) -> None:
        """Quote the buy before counting the position.

        The entry timestamp and price stay the feed print's values, so the
        result remains PIT. If the route is missing the pending entry is kept
        (not re-armed at a new timestamp) and a later print inside the window
        retries; the next print after the window expires is dropped.
        """
        mint = pending.mint
        if mint in self.quote_inflight:
            return
        last = self.quote_last_attempt.get(mint)
        if last is not None and entry_ts - last < 250:
            return
        self.quote_inflight.add(mint)
        self.quote_last_attempt[mint] = entry_ts
        task = asyncio.create_task(
            self._quoted_open(pending, entry_ts, entry_px)
        )
        self.quote_tasks.add(task)
        task.add_done_callback(self.quote_tasks.discard)

    async def _quoted_open(
        self,
        pending: PendingEntry,
        entry_ts: int,
        entry_px: float,
    ) -> None:
        """Retry the buy quote until the entry window closes.

        A freshly migrated mint is often not indexed by Jupiter for a second or
        two. The original print keeps the entry timestamp and price (PIT), while
        the route is retried every 400 ms so a live order would not be dropped
        on the first ``quote_not_ready``.
        """
        opened = False
        rejection: str | None = None
        for _ in range(8):
            row = await self._quote_entry(
                pending.mint, entry_ts, self.config.notional_sol
            )
            if row.get("ok"):
                rejection = self._entry_quote_rejection(row, entry_px)
                if rejection is None:
                    if self.pending.get(pending.mint) is pending:
                        self._open(
                            pending,
                            entry_ts,
                            entry_px,
                            entry_quote=row,
                        )
                        opened = True
                    break
                # A guard rejection is definitive: retrying the same route just
                # burns quotes. Drop the candidate so later prints cannot
                # re-enter it.
                if self.pending.pop(pending.mint, None) is pending:
                    self.skips[rejection] += 1
                self.quote_inflight.discard(pending.mint)
                LOGGER.info(
                    "entry quote rejected for %s (%s); candidate dropped",
                    pending.mint,
                    rejection,
                )
                return
            else:
                rejection = "entry_quote_unavailable"
            if self.pending.get(pending.mint) is not pending:
                break
            if int(time.time() * 1000) >= pending.expires_ts:
                break
            await asyncio.sleep(0.4)
        self.quote_inflight.discard(pending.mint)
        if not opened and self.pending.get(pending.mint) is pending:
            reason = rejection or "entry_quote_unavailable"
            self.skips[reason] += 1
            LOGGER.info(
                "entry quote rejected for %s (%s); the entry window closed",
                pending.mint,
                reason,
            )

    def _entry_quote_rejection(
        self, row: dict[str, Any], entry_px: float
    ) -> str | None:
        """Return the v3 guard that rejects a buy route, if any.

        The guards are data-integrity checks, not return filters: a 0.1 SOL
        order in a >= 30 SOL pool should not show a double-digit impact, and a
        route should price the market the feed print belongs to.
        """
        ceiling = self.config.max_entry_price_impact_pct
        impact = row.get("price_impact_pct")
        if ceiling > 0 and impact is not None and impact <= -ceiling:
            return "entry_quote_impact"
        gap = self.config.max_entry_price_gap
        quote_px = row.get("price_sol")
        if gap > 0 and quote_px and entry_px > 0:
            ratio = quote_px / entry_px
            if ratio > gap or ratio * gap < 1.0:
                return "entry_quote_price_gap"
        return None

    def _open(
        self,
        pending: PendingEntry,
        entry_ts: int,
        entry_px: float,
        *,
        entry_quote: dict[str, Any] | None = None,
    ) -> None:
        if self.pending.get(pending.mint) is not pending:
            return
        del self.pending[pending.mint]
        balance_before = self.balance_sol()
        position = Position(
            mint=pending.mint,
            trigger_ts=pending.trigger_ts,
            entry_ts=entry_ts,
            entry_px=entry_px,
            notional_sol=self.config.notional_sol,
            liquidity_sol=pending.liquidity_sol,
            pool=pending.pool,
            mcap_sol=pending.mcap_sol,
            delay_ms=entry_ts - pending.trigger_ts,
            last_px=entry_px,
            last_ts=entry_ts,
            quote_mint=pending.quote_mint,
            entry_out_amount=(
                int(entry_quote["out_amount"])
                if entry_quote and entry_quote.get("out_amount")
                else None
            ),
        )
        self.positions[position.mint] = position
        self.prints[position.mint].append((entry_ts, entry_px))
        balance_after = self.balance_sol()
        self.persist_state()
        LOGGER.info(
            "entry %s pool=%s liq=%.1f delay=%dms px=%.9g",
            position.mint,
            position.pool,
            position.liquidity_sol,
            position.delay_ms,
            position.entry_px,
        )
        if self.quotes is not None:
            if entry_quote is None:
                self._schedule_quote(self._observe_entry_quote(position))
            else:
                self._schedule_quote(
                    self._quote_roundtrip(position, entry_quote)
                )
        self._notify(
            format_open_message(
                position,
                entry_quote,
                open_count=len(self.positions),
                max_open=self.config.max_open,
                balance_before=balance_before,
                balance_after=balance_after,
            )
        )

    def _expire(self, pending: PendingEntry) -> None:
        if self.pending.pop(pending.mint, None) is not None:
            self.skips["entry_window_expired"] += 1

    def _close(
        self,
        position: Position,
        exit_px: float | None,
        exit_ts: int,
        reason: str,
    ) -> None:
        balance_before = self.balance_sol()
        ret, pnl = trade_return(
            position.entry_px,
            exit_px,
            fee=self.config.fee,
            notional_sol=position.notional_sol,
        )
        trade = {
            "mint": position.mint,
            "trigger_ts": position.trigger_ts,
            "entry_ts": position.entry_ts,
            "entry_px": position.entry_px,
            "exit_ts": exit_ts,
            "exit_px": exit_px,
            "return_pct": ret,
            "pnl_sol": pnl,
            "liquidity_sol": position.liquidity_sol,
            "pool": position.pool,
            "quote_mint": position.quote_mint,
            "mcap_sol": position.mcap_sol,
            "delay_ms": position.delay_ms,
            "exit_reason": reason,
            "entry_out_amount": position.entry_out_amount,
        }
        self._append_trade(trade)
        self.positions.pop(position.mint, None)
        self.prints.pop(position.mint, None)
        balance_after = self.balance_sol()
        self.persist_state()
        LOGGER.info(
            "exit %s reason=%s ret=%.1f%% pnl=%.4f SOL",
            position.mint,
            reason,
            ret * 100.0,
            pnl,
        )
        if self.quotes is not None:
            self._schedule_quote(self._quote_exit(position, trade))
        self._notify(
            format_close_message(
                trade,
                stats=self.stats(),
                open_count=len(self.positions),
                balance_before=balance_before,
                balance_after=balance_after,
            )
        )

    # -- Jupiter route checks ---------------------------------------------
    def _schedule_quote(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self.quote_tasks.add(task)
        task.add_done_callback(self.quote_tasks.discard)

    def _append_quote(self, row: dict[str, Any]) -> None:
        self.config.run_dir.mkdir(parents=True, exist_ok=True)
        with self.quotes_path.open("a", encoding="utf-8") as handle:
            handle.write(_dumps(row) + "\n")

    async def _quote_entry(
        self, mint: str, entry_ts: int, notional_sol: float
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "kind": "entry",
            "mint": mint,
            "entry_ts": entry_ts,
            "notional_sol": notional_sol,
            "quoted_at": int(time.time() * 1000),
        }
        started = time.monotonic()
        try:
            assert self.quotes is not None
            quote = await asyncio.wait_for(
                self.quotes.entry_quote(mint, notional_sol, None),
                timeout=self.config.quote_timeout_s + 2.0,
            )
        except Exception as exc:  # noqa: BLE001 - a failed quote is a record
            reason = getattr(exc, "reason", type(exc).__name__)
            row.update(
                {
                    "ok": False,
                    "error": f"{reason}: {exc}" if str(exc) else reason,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                }
            )
            self.quote_errors["entry"] += 1
        else:
            row.update(
                {
                    "ok": True,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                    "price_sol": quote.price_sol,
                    "in_amount": quote.in_amount,
                    "out_amount": quote.out_amount,
                    "price_impact_pct": quote.price_impact_pct,
                    "slippage_bps": quote.slippage_bps,
                    "latency_ms": quote.latency_ms,
                    "router": quote.router,
                    "request_id": quote.request_id,
                }
            )
            self.quote_ok["entry"] += 1
        self._append_quote(row)
        return row

    async def _observe_entry_quote(self, position: Position) -> None:
        """Record the buy quote when the gate is in record-only mode."""
        row = await self._quote_entry(
            position.mint, position.entry_ts, self.config.notional_sol
        )
        if row.get("ok") and row.get("out_amount"):
            position.entry_out_amount = int(row["out_amount"])
            self.persist_state()
        await self._quote_roundtrip(position, row)

    async def _quote_roundtrip(
        self, position: Position, entry_row: dict[str, Any] | None
    ) -> dict[str, Any]:
        """Sell-quote the exact tokens the buy quote returned.

        This is the live-parity check that a freshly bought position can be
        sold at all. It is recorded, never used to move the paper PnL.
        """
        row: dict[str, Any] = {
            "kind": "roundtrip",
            "mint": position.mint,
            "entry_ts": position.entry_ts,
            "notional_sol": position.notional_sol,
            "quoted_at": int(time.time() * 1000),
        }
        amount_raw = entry_row.get("out_amount") if entry_row else None
        if not amount_raw:
            row.update({"ok": False, "error": "entry quote has no out_amount"})
            self.quote_errors["roundtrip"] += 1
            self._append_quote(row)
            return row
        started = time.monotonic()
        try:
            assert self.quotes is not None
            quote = await asyncio.wait_for(
                self.quotes.sell_quote_raw(
                    position.mint, int(amount_raw), action="roundtrip"
                ),
                timeout=self.config.quote_timeout_s + 2.0,
            )
        except Exception as exc:  # noqa: BLE001 - a failed quote is a record
            reason = getattr(exc, "reason", type(exc).__name__)
            row.update(
                {
                    "ok": False,
                    "error": f"{reason}: {exc}" if str(exc) else reason,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                }
            )
            self.quote_errors["roundtrip"] += 1
        else:
            out_sol = (
                quote.out_amount / 1_000_000_000
                if quote.out_amount is not None
                else None
            )
            row.update(
                {
                    "ok": True,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                    "amount_raw": int(amount_raw),
                    "out_sol": out_sol,
                    "recovery_ratio": (
                        out_sol / position.notional_sol
                        if out_sol is not None and position.notional_sol
                        else None
                    ),
                    "price_sol": quote.price_sol,
                    "price_impact_pct": quote.price_impact_pct,
                    "slippage_bps": quote.slippage_bps,
                    "latency_ms": quote.latency_ms,
                    "router": quote.router,
                    "request_id": quote.request_id,
                }
            )
            self.quote_ok["roundtrip"] += 1
        self._append_quote(row)
        return row

    async def _quote_exit(
        self, position: Position, trade: dict[str, Any]
    ) -> dict[str, Any]:
        row: dict[str, Any] = {
            "kind": "exit",
            "mint": position.mint,
            "entry_ts": position.entry_ts,
            "exit_reason": trade.get("exit_reason"),
            "quoted_at": int(time.time() * 1000),
        }
        size_tokens = position.notional_sol / position.entry_px
        amount_raw = position.entry_out_amount
        started = time.monotonic()
        quote = None
        last_exc: Exception | None = None
        attempts = 0
        for attempt in range(3):
            attempts = attempt + 1
            try:
                assert self.quotes is not None
                if amount_raw:
                    quote = await asyncio.wait_for(
                        self.quotes.sell_quote_raw(
                            position.mint, int(amount_raw), action="exit"
                        ),
                        timeout=self.config.quote_timeout_s + 2.0,
                    )
                else:
                    quote = await asyncio.wait_for(
                        self.quotes.exit_quote(
                            position.mint, size_tokens, position.entry_px
                        ),
                        timeout=self.config.quote_timeout_s + 2.0,
                    )
            except Exception as exc:  # noqa: BLE001 - retry then record
                last_exc = exc
                if attempt < 2:
                    await asyncio.sleep(0.5)
            else:
                break
        if quote is None:
            assert last_exc is not None
            reason = getattr(last_exc, "reason", type(last_exc).__name__)
            row.update(
                {
                    "ok": False,
                    "error": f"{reason}: {last_exc}"
                    if str(last_exc)
                    else reason,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                    "attempts": attempts,
                    "amount_raw": int(amount_raw) if amount_raw else None,
                }
            )
            self.quote_errors["exit"] += 1
        else:
            row.update(
                {
                    "ok": True,
                    "ms": round((time.monotonic() - started) * 1000, 1),
                    "attempts": attempts,
                    "amount_raw": int(amount_raw) if amount_raw else None,
                    "price_sol": quote.price_sol,
                    "in_amount": quote.in_amount,
                    "out_amount": quote.out_amount,
                    "price_impact_pct": quote.price_impact_pct,
                    "slippage_bps": quote.slippage_bps,
                    "latency_ms": quote.latency_ms,
                    "router": quote.router,
                    "request_id": quote.request_id,
                }
            )
            self.quote_ok["exit"] += 1
        self._append_quote(row)
        return row

    # -- notifications ----------------------------------------------------
    def _notify(self, text: str, *, silent: bool = False) -> None:
        if (
            self.notifier is not None
            and self._notifier_ready
            and self.notifier.enabled
        ):
            self.notifier.schedule(
                self.notifier.send_markdown(text, silent=silent)
            )

    def toggle_pause(self, reason: str = "operator") -> None:
        self.paused = not self.paused
        state = "paused" if self.paused else "resumed"
        LOGGER.info("%s (%s)", state, reason)
        self.write_summary(force=True)
        stats = self.stats()
        icon = "⏸️" if self.paused else "▶️"
        title = "ENTRIES PAUSED" if self.paused else "ENTRIES RESUMED"
        self._notify(
            "\n".join(
                [
                    f"{icon} **{title}**",
                    _DIVIDER,
                    f"📝 **Reason** · `{reason}`",
                    "🧠 **Rule** · `scanner_pumpfun_amm_migrate_liquidity_v1`",
                    f"📊 **Open positions** · `{len(self.positions)}`",
                    f"📈 **Session** · `{stats['closed']} trades · "
                    f"{stats['pnl_sol']:+.4f} SOL`",
                    _DIVIDER,
                    "🧪 Paper only · `SIGUSR1` toggles entries",
                ]
            )
        )

    async def start_notifier(self) -> None:
        if self.notifier is None:
            return
        if not self.notifier.enabled:
            LOGGER.warning(
                "notifications requested but TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID "
                "are not configured; continuing without Telegram"
            )
            return
        if await self.notifier.start():
            self._notifier_ready = True
            await self.notifier.send_markdown(self._startup_message())
        else:
            LOGGER.warning("Telegram reporter failed to start")

    async def stop_notifier(self, reason: str) -> None:
        if self.notifier is None or not self._notifier_ready:
            return
        try:
            await self.notifier.send_markdown(
                self._shutdown_message(reason), silent=True
            )
            await self.notifier.flush()
        finally:
            self._notifier_ready = False
            await self.notifier.stop()

    def _startup_message(self) -> str:
        quote_mode = (
            "required"
            if self.config.entry_quote_required
            else ("recorded" if self.quotes is not None else "off")
        )
        return "\n".join(
            [
                "🚀 **PAPER LANE ONLINE**",
                _DIVIDER,
                "🧠 **Rule** · `scanner_pumpfun_amm_migrate_liquidity_v1`",
                f"📁 **Sample** · `{self.config.run_dir.name}`",
                "📡 **Source** · PumpAPI websocket",
                f"🎯 **Trigger** · Migration · WSOL · "
                f"≥`{self.config.min_liquidity_sol:g} SOL`",
                f"⚡ **Entry** · First BUY ≤`{self.config.entry_window_ms / 1000:g} s` · "
                f"≥`{self.config.min_notional_sol:g} SOL`",
                f"⏳ **Exit** · `{self.config.horizon_ms / 1000:g} s` mark · "
                f"`{self.config.freshness_ms / 1000:g} s` freshness",
                f"📦 **Size** · `{self.config.notional_sol:g} SOL` · "
                f"fee `{self.config.fee * 100:g}%/side`",
                f"💳 **Cash** · `{self.balance_sol():.4f} SOL` · "
                f"start `{self.config.starting_sol:g} SOL`",
                f"💱 **Jupiter quotes** · `{quote_mode}`",
                f"♻️ **Resumed** · `{len(self.positions)} open · "
                f"{len(self.trades)} closed`",
                _DIVIDER,
                f"🕒 **Started** · `{_utc(self._started_at)}`",
                "🧪 Paper only · `SIGUSR1` pauses/resumes entries",
            ]
        )

    def _shutdown_message(self, reason: str) -> str:
        stats = self.stats()
        runtime = _duration(time.monotonic() - self._started_mono)
        return "\n".join(
            [
                "🛑 **PAPER LANE STOPPED**",
                _DIVIDER,
                f"📝 **Reason** · `{reason}`",
                f"⏱️ **Runtime** · `{runtime}`",
                f"📊 **Closed** · `{stats['closed']}` · "
                f"**Open** `{stats['open']}` · "
                f"**Pending** `{stats['pending']}`",
                "",
                f"💰 **PnL** · `{stats['pnl_sol']:+.4f} SOL`",
                f"🎯 **Win rate** · `{_rate(stats['win_rate'])}` · "
                f"**Median** `{_pct(stats['median_return'])}`",
                f"💱 **Quotes** · entry `{self.quote_ok['entry']}/"
                f"{self.quote_errors['entry']}` · roundtrip "
                f"`{self.quote_ok['roundtrip']}/"
                f"{self.quote_errors['roundtrip']}` · exit "
                f"`{self.quote_ok['exit']}/{self.quote_errors['exit']}` "
                "_(ok/err)_",
                f"💳 **Cash** · `{self.balance_sol():.4f} SOL` · "
                f"start `{self.config.starting_sol:g} SOL`",
                _DIVIDER,
                "♻️ Open positions were persisted and will resume",
            ]
        )

    def close_due(self, now_ms: int) -> None:
        for position in list(self.positions.values()):
            deadline = position.entry_ts + self.config.horizon_ms
            if now_ms < deadline:
                continue
            exit_px = pick_exit_price(
                self.prints.get(position.mint, ()),
                deadline,
                freshness_ms=self.config.freshness_ms,
            )
            self._close(
                position,
                exit_px,
                deadline,
                "horizon" if exit_px is not None else "write_off",
            )

    def expire_pending(self, now_ms: int) -> None:
        for pending in list(self.pending.values()):
            if now_ms > pending.expires_ts:
                self._expire(pending)

    # -- stats ------------------------------------------------------------
    def balance_sol(self) -> float:
        """Cash balance: starting SOL, plus realised PnL, minus open notional."""
        realised = sum(float(t["pnl_sol"]) for t in self.trades)
        deployed = sum(p.notional_sol for p in self.positions.values())
        return self.config.starting_sol + realised - deployed

    def stats(self) -> dict[str, Any]:
        pnls = [float(t["pnl_sol"]) for t in self.trades]
        rets = [float(t["return_pct"]) for t in self.trades]
        wins = sum(1 for value in pnls if value > 0)
        gains = sum(value for value in pnls if value > 0)
        losses = -sum(value for value in pnls if value < 0)
        ordered = sorted(rets)

        def percentile(q: float) -> float | None:
            if not ordered:
                return None
            index = min(len(ordered) - 1, int(q * len(ordered)))
            return ordered[index]

        return {
            "closed": len(pnls),
            "open": len(self.positions),
            "pending": len(self.pending),
            "win_rate": (wins / len(pnls)) if pnls else None,
            "pnl_sol": sum(pnls) if pnls else 0.0,
            "profit_factor": (gains / losses) if losses else None,
            "mean_return": (sum(rets) / len(rets)) if rets else None,
            "median_return": percentile(0.5),
            "p10_return": percentile(0.10),
            "p90_return": percentile(0.90),
            "catastrophic": (
                sum(1 for value in rets if value <= -0.99) / len(rets)
                if rets
                else None
            ),
            "skips": dict(self.skips),
            "filter_credits_spent": (
                self.recorder.credits_spent if self.recorder else 0.0
            ),
            "cabalspy_calls": (
                self.recorder.cabalspy_calls if self.recorder else 0
            ),
            "paused": self.paused,
            "starting_sol": self.config.starting_sol,
            "balance_sol": self.balance_sol(),
            "quotes_ok": dict(self.quote_ok),
            "quotes_failed": dict(self.quote_errors),
            "started_at": self._started_at,
        }

    def write_summary(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_summary < 15.0:
            return
        self._last_summary = now
        if self.positions:
            # Save the latest marks so a restart does not treat a live
            # position as stale and write it off.
            self.persist_state()
        payload = {
            "rule": "scanner_pumpfun_amm_migrate_liquidity_v1",
            "mode": "paper",
            "config": {
                "min_liquidity_sol": self.config.min_liquidity_sol,
                "horizon_ms": self.config.horizon_ms,
                "freshness_ms": self.config.freshness_ms,
                "entry_window_ms": self.config.entry_window_ms,
                "min_notional_sol": self.config.min_notional_sol,
                "notional_sol": self.config.notional_sol,
                "fee": self.config.fee,
                "record_filters": self.config.record_filters,
                "cabalspy_sample": self.config.cabalspy_sample,
                "quote_checks": self.config.quote_checks,
                "entry_quote_required": self.config.entry_quote_required,
                "max_entry_price_impact_pct": (
                    self.config.max_entry_price_impact_pct
                ),
                "max_entry_price_gap": self.config.max_entry_price_gap,
            },
            "stats": self.stats(),
            "updated_at": int(time.time() * 1000),
        }
        self.summary_path.write_text(_dumps(payload), encoding="utf-8")

    # -- lifecycle --------------------------------------------------------
    def request_stop(self) -> None:
        self._stop.set()

    async def tick_loop(self) -> None:
        interval = max(0.05, self.config.tick_ms / 1000.0)
        while not self._stop.is_set():
            now = int(time.time() * 1000)
            self.expire_pending(now)
            self.close_due(now)
            self.write_summary()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def run(self) -> None:
        self._started_mono = time.monotonic()
        self._started_at = int(time.time() * 1000)
        self.load_state()
        self.persist_state()
        await self.start_notifier()
        self._tick_task = asyncio.create_task(self.tick_loop())
        started = time.monotonic()
        backoff = 1.0
        try:
            while not self._stop.is_set():
                if self.config.max_seconds and (
                    time.monotonic() - started >= self.config.max_seconds
                ):
                    self._stop_reason = "max_seconds"
                    break
                try:
                    async with websockets.connect(
                        self.config.url,
                        ping_interval=20,
                        ping_timeout=20,
                        max_size=2**24,
                    ) as websocket:
                        LOGGER.info("connected to %s", self.config.url)
                        backoff = 1.0
                        async for raw in websocket:
                            self.handle_raw(raw)
                            if self._stop.is_set():
                                break
                            if self.config.max_seconds and (
                                time.monotonic() - started
                                >= self.config.max_seconds
                            ):
                                self._stop_reason = "max_seconds"
                                self._stop.set()
                                break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # network/protocol errors are expected
                    LOGGER.warning("stream error: %s", exc)
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, 30.0)
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        self._stop.set()
        # A shutdown is not a market event, so open positions are persisted and
        # resumed on the next start. If the window already passed while the
        # lane was down, ``load_state`` closes them as ``resume_expired``.
        self.persist_state()
        self.write_summary(force=True)
        if self._tick_task is not None:
            self._tick_task.cancel()
            await asyncio.gather(self._tick_task, return_exceptions=True)
        if self.quote_tasks:
            for task in list(self.quote_tasks):
                task.cancel()
            await asyncio.gather(*self.quote_tasks, return_exceptions=True)
        if self.recorder is not None:
            await self.recorder.aclose()
        if self.quotes is not None:
            await self.quotes.close()
        LOGGER.info("stopped: %s", _dumps(self.stats()))
        await self.stop_notifier(self._stop_reason)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def load_env(path: Path) -> dict[str, str]:
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip()
    env.update(os.environ)
    return env


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", default="paper", choices=("paper",))
    parser.add_argument(
        "--run-dir",
        type=Path,
        default=Path("output/paper/stream_migrate_v1"),
    )
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--url", default=DEFAULT_URL)
    parser.add_argument("--min-liquidity-sol", type=float, default=30.0)
    parser.add_argument("--horizon-s", type=float, default=60.0)
    parser.add_argument("--freshness-ms", type=int, default=60_000)
    parser.add_argument("--entry-window-ms", type=int, default=5_000)
    parser.add_argument("--min-notional-sol", type=float, default=0.01)
    parser.add_argument("--notional-sol", type=float, default=0.1)
    parser.add_argument(
        "--starting-sol",
        type=float,
        default=10.0,
        help="paper cash ledger opening balance",
    )
    parser.add_argument("--fee", type=float, default=0.0125)
    parser.add_argument("--max-open", type=int, default=10)
    parser.add_argument("--max-seconds", type=float, default=0.0)
    parser.add_argument(
        "--record-filters",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    parser.add_argument(
        "--record-min-liquidity-sol", type=float, default=0.0
    )
    parser.add_argument(
        "--cabalspy-sample",
        type=float,
        default=1.0,
        help="fraction of migrations to snapshot on CabalSpy (10 credits each)",
    )
    parser.add_argument("--filter-concurrency", type=int, default=4)
    parser.add_argument("--filter-timeout-s", type=float, default=12.0)
    parser.add_argument(
        "--quote-checks",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="quote every entry buy and exit sell through Jupiter",
    )
    parser.add_argument(
        "--entry-quote-required",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="skip an entry when Jupiter cannot quote the buy",
    )
    parser.add_argument("--quote-slippage-bps", type=int, default=50)
    parser.add_argument("--quote-max-slippage-bps", type=int, default=1000)
    parser.add_argument("--quote-timeout-s", type=float, default=8.0)
    parser.add_argument(
        "--max-entry-price-impact-pct",
        type=float,
        default=0.0,
        help="reject a buy route at or beyond this negative impact (0 = off)",
    )
    parser.add_argument(
        "--max-entry-price-gap",
        type=float,
        default=0.0,
        help="reject a buy quote this many times away from the feed price "
        "(0 = off)",
    )
    parser.add_argument(
        "--notify",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Telegram notifications on start/pause/open/close/stop",
    )
    parser.add_argument("--log-level", default="INFO")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.mode != "paper":
        raise SystemExit("only --mode paper is allowed")
    if not 0.0 <= args.cabalspy_sample <= 1.0:
        raise SystemExit("--cabalspy-sample must be between 0 and 1")
    if args.starting_sol <= 0:
        raise SystemExit("--starting-sol must be positive")
    if not 0.0 <= args.max_entry_price_impact_pct <= 100.0:
        raise SystemExit("--max-entry-price-impact-pct must be 0..100")
    if args.max_entry_price_gap < 0:
        raise SystemExit("--max-entry-price-gap must be >= 0")
    if not 0 <= args.quote_slippage_bps <= args.quote_max_slippage_bps <= 10_000:
        raise SystemExit(
            "--quote-slippage-bps must be between 0 and "
            "--quote-max-slippage-bps, and the maximum at most 10000"
        )
    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    # httpx logs full request URLs at INFO; the Helius key travels in the query
    # string, so keep that logger quiet regardless of --log-level.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    config = LaneConfig(
        run_dir=args.run_dir,
        url=args.url,
        min_liquidity_sol=args.min_liquidity_sol,
        horizon_ms=int(args.horizon_s * 1000),
        freshness_ms=args.freshness_ms,
        entry_window_ms=args.entry_window_ms,
        min_notional_sol=args.min_notional_sol,
        notional_sol=args.notional_sol,
        starting_sol=args.starting_sol,
        fee=args.fee,
        max_open=args.max_open,
        max_seconds=args.max_seconds,
        record_filters=args.record_filters,
        record_min_liquidity_sol=args.record_min_liquidity_sol,
        cabalspy_sample=args.cabalspy_sample,
        filter_concurrency=args.filter_concurrency,
        filter_timeout_s=args.filter_timeout_s,
        quote_checks=args.quote_checks,
        entry_quote_required=args.entry_quote_required,
        quote_slippage_bps=args.quote_slippage_bps,
        quote_max_slippage_bps=args.quote_max_slippage_bps,
        quote_timeout_s=args.quote_timeout_s,
        max_entry_price_impact_pct=args.max_entry_price_impact_pct,
        max_entry_price_gap=args.max_entry_price_gap,
        notify=args.notify,
    )
    env = load_env(args.env_file)
    lane = StreamMigrateLane(config, env)

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):
                loop.add_signal_handler(sig, lane.request_stop)
        with contextlib.suppress(NotImplementedError, AttributeError):
            loop.add_signal_handler(signal.SIGUSR1, lane.toggle_pause)
        await lane.run()

    asyncio.run(runner())
    return 0


if __name__ == "__main__":
    sys.exit(main())
