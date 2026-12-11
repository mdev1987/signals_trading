#!/usr/bin/env python3
"""Daily regime line for a stream-migrate paper run.

Reads a finished-or-running run directory and prints one compact summary plus a
per-day table, so the things that actually decide the strategy are visible
without opening the JSONL files:

* the gross move the lane is capturing (median ``return_pct``), against the
  round-trip break-even of the configured size and pool depth;
* how much of the flow the first-print gate is rejecting;
* the 30 s crash rate;
* whether the exit mark is reachable at the Jupiter quote.

It is read-only and never writes into the run directory, so it is safe to run
against a live lane. Exit code is 1 when a hard tripwire fires (the
pre-registered falsification rules), 0 otherwise, so cron or a wrapper can
alert on it.

    python3 src/v8_regime_monitor.py \
        --run-dir output/paper/stream_migrate_v8_firstprint05_20261206

    # also send the short line to Telegram (TELEGRAM_* are read from .env)
    python3 src/v8_regime_monitor.py --notify

Tripwires, all taken from ``docs/V8_FIRST_PRINT_PREREGISTRATION.md``:

HARD  crash rate (30 s return <= -60 %) above 2.5 % at >= 300 closed trades
HARD  profit factor below 1.0 at >= 1,000 closed trades
WATCH gate rejects >= 95 % of first prints (the absolute cut has drifted above
      the regime's first-print distribution)
WATCH median gross move below the round-trip break-even
WATCH median exit quote more than 5 % below the feed mark
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import statistics
import sys
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]

CRASH_RETURN = -0.60
CRASH_LIMIT = 0.025
CRASH_MIN_TRADES = 300
PF_MIN_TRADES = 1_000
STARVED_LIMIT = 0.95
EXIT_GAP_WATCH = -0.05


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not path.exists():
        return rows
    with path.open() as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                # A run that is being appended to can end mid-line.
                continue
    return rows


def day_of(trade: dict[str, Any]) -> str:
    return dt.datetime.fromtimestamp(
        trade["entry_ts"] / 1000.0, dt.UTC
    ).strftime("%Y-%m-%d")


def pnl_list(trades: Iterable[dict[str, Any]]) -> list[float]:
    return [float(t["pnl_sol"]) for t in trades]


def profit_factor(trades: list[dict[str, Any]]) -> float | None:
    pnl = pnl_list(trades)
    gains = sum(x for x in pnl if x > 0)
    losses = -sum(x for x in pnl if x < 0)
    if losses <= 0:
        return math.inf if gains else None
    return gains / losses


def win_rate(trades: list[dict[str, Any]]) -> float | None:
    if not trades:
        return None
    return sum(1 for t in trades if t["pnl_sol"] > 0) / len(trades)


def median_return(trades: list[dict[str, Any]]) -> float | None:
    if not trades:
        return None
    return statistics.median(float(t["return_pct"]) for t in trades)


def crash_rate(trades: list[dict[str, Any]]) -> float | None:
    if not trades:
        return None
    return sum(1 for t in trades if t["return_pct"] <= CRASH_RETURN) / len(trades)


def break_even_gross(
    fee: float, notional_sol: float, depth_sol: float | None
) -> float:
    """Round-trip gross move needed to break even.

    Fee both ways plus constant-product impact on both legs. The pool depth is
    the median ``liquidity_sol`` of the sample, so this is a central estimate,
    not a per-trade bound.
    """
    impact = 0.0
    if depth_sol and depth_sol > 0:
        impact = notional_sol / depth_sol
    return (1.0 + fee) ** 2 * (1.0 + impact) ** 2 - 1.0


def exit_quote_gap(
    quotes: list[dict[str, Any]], trades: list[dict[str, Any]]
) -> float | None:
    """Median ``exit quote / feed exit mark - 1``.

    Negative means the quote you could actually sell into is below the mark the
    lane books, i.e. the paper PnL is optimistic by that much.
    """
    by_key = {
        (q["mint"], q["entry_ts"]): q["price_sol"]
        for q in quotes
        if q.get("kind") == "exit" and q.get("ok") and q.get("price_sol")
    }
    gaps = []
    for trade in trades:
        px = by_key.get((trade["mint"], trade["entry_ts"]))
        if px and trade.get("exit_px"):
            gaps.append(px / trade["exit_px"] - 1.0)
    if not gaps:
        return None
    return statistics.median(gaps)


def gate_reject_share(summary: dict[str, Any]) -> float | None:
    """Share of first prints rejected by the dust gate.

    The denominator must be the prints the gate actually saw. ``closed`` is
    wrong because a candidate that passes the gate can still be dropped by the
    Jupiter entry filters, which inflated the rejection rate. ``first_print_
    accepted`` is incremented at the gate, before quoting. Older state files
    lack it; those fall back to ``closed`` and the figure is a lower bound.
    """
    stats = summary.get("stats", {})
    rejected = int(stats.get("skips", {}).get("first_print_too_small", 0) or 0)
    accepted = stats.get("first_print_accepted")
    if accepted is None:
        accepted = stats.get("closed", 0)
    total = rejected + int(accepted or 0)
    if total <= 0:
        return None
    return rejected / total


def summarise(run_dir: Path, fee: float, notional_sol: float) -> dict[str, Any]:
    trades = load_jsonl(run_dir / "trades.jsonl")
    quotes = load_jsonl(run_dir / "quotes.jsonl")
    summary: dict[str, Any] = {}
    summary_path = run_dir / "summary.json"
    if summary_path.exists():
        try:
            summary = json.loads(summary_path.read_text())
        except (OSError, json.JSONDecodeError):
            # The lane now replaces the file atomically, but a reader on an
            # older run directory (or a transient I/O error) must not crash.
            summary = {}

    config = summary.get("config", {})
    fee = float(config.get("fee", fee))
    notional_sol = float(config.get("notional_sol", notional_sol))

    depths = sorted(
        float(t["liquidity_sol"]) for t in trades if t.get("liquidity_sol")
    )
    depth = statistics.median(depths) if depths else None

    days: dict[str, list[dict[str, Any]]] = {}
    for trade in trades:
        days.setdefault(day_of(trade), []).append(trade)

    per_day = [
        {
            "day": day,
            "n": len(rows),
            "pnl": sum(pnl_list(rows)),
            "win": win_rate(rows),
            "median": median_return(rows),
        }
        for day, rows in sorted(days.items())
    ]

    mean = statistics.mean(pnl_list(trades)) if trades else None
    sd = statistics.stdev(pnl_list(trades)) if len(trades) > 1 else None
    t_stat = None
    if mean is not None and sd and sd > 0:
        t_stat = mean / (sd / math.sqrt(len(trades)))

    first_prints = [
        float(t["entry_notional_sol"]) for t in trades if t.get("entry_notional_sol")
    ]

    cases: dict[str, Any] = {
        "closed": len(trades),
        "open": int(summary.get("stats", {}).get("open", 0)),
        "pnl": sum(pnl_list(trades)),
        "profit_factor": profit_factor(trades),
        "win": win_rate(trades),
        "median": median_return(trades),
        "t": t_stat,
        "crash": crash_rate(trades),
        "depth": depth,
        "break_even": break_even_gross(fee, notional_sol, depth),
        "gate_reject": gate_reject_share(summary),
        "first_print_median": statistics.median(first_prints)
        if first_prints
        else None,
        "exit_gap": exit_quote_gap(quotes, trades),
        "fee": fee,
        "notional_sol": notional_sol,
        "days": per_day,
    }
    cases["tripwires"] = evaluate_tripwires(cases)
    return cases


def evaluate_tripwires(cases: dict[str, Any]) -> list[tuple[str, str]]:
    fired: list[tuple[str, str]] = []
    n = cases["closed"]

    crash = cases["crash"]
    if crash is not None and n >= CRASH_MIN_TRADES and crash > CRASH_LIMIT:
        fired.append(("HARD", f"crash rate {crash:.1%} > {CRASH_LIMIT:.1%} at {n}"))

    pf = cases["profit_factor"]
    if pf is not None and n >= PF_MIN_TRADES and pf < 1.0:
        fired.append(("HARD", f"profit factor {pf:.2f} < 1.00 at {n}"))

    reject = cases["gate_reject"]
    if reject is not None and reject >= STARVED_LIMIT:
        fired.append(
            (
                "WATCH",
                f"gate rejects {reject:.1%} of first prints "
                "(the absolute 0.5 cut has drifted above the regime)",
            )
        )

    median = cases["median"]
    if median is not None and median < cases["break_even"]:
        fired.append(
            (
                "WATCH",
                f"median gross {median:+.2%} below break-even "
                f"{cases['break_even']:+.2%}",
            )
        )

    gap = cases["exit_gap"]
    if gap is not None and gap < EXIT_GAP_WATCH:
        fired.append(("WATCH", f"exit quote {gap:+.1%} vs the feed mark"))

    return fired


def _pct(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value * 100:+.{digits}f}%"


def _plain(value: float | None, fmt: str) -> str:
    return "n/a" if value is None else format(value, fmt)


def render(cases: dict[str, Any], run_dir: Path) -> str:
    defaults: dict[str, Any] = {
        "open": 0, "pnl": 0.0, "win": None, "median": None, "t": None,
        "crash": None, "depth": None, "gate_reject": None,
        "first_print_median": None, "exit_gap": None, "days": [],
        "profit_factor": None, "break_even": 0.0, "tripwires": [],
    }
    cases = {**defaults, **cases}
    lines = [
        f"== {run_dir.name} ==",
        "closed {n}  open {opn}  pnl {pnl:+.4f} SOL  PF {pf}  win {win}  "
        "median {median}  t {t}".format(
            n=cases["closed"],
            opn=cases.get("open", 0),
            pnl=cases["pnl"],
            pf=_plain(cases["profit_factor"], ".2f"),
            win=_plain(
                None if cases["win"] is None else cases["win"] * 100, ".1f"
            )
            + ("%" if cases["win"] is not None else ""),
            median=_pct(cases["median"]),
            t=_plain(cases["t"], "+.2f"),
        ),
        "regime  first-print med {fp} SOL  gate rejects {rej}  crash {crash}  "
        "pool depth {depth} SOL  break-even {be}  exit quote {gap}".format(
            fp=_plain(cases["first_print_median"], ".2f"),
            rej=_plain(
                None if cases["gate_reject"] is None else cases["gate_reject"] * 100,
                ".1f",
            )
            + ("%" if cases["gate_reject"] is not None else ""),
            crash=_pct(cases["crash"]),
            depth=_plain(cases["depth"], ".0f"),
            be=_pct(cases["break_even"], 2),
            gap=_pct(cases["exit_gap"]),
        ),
        "",
        f"{'day':10s} {'n':>4s} {'pnl':>10s} {'win':>6s} {'median':>8s}",
    ]
    for row in cases["days"]:
        row_win = (
            "n/a" if row["win"] is None else "{:.0f}%".format(row["win"] * 100)
        )
        lines.append(
            "{day:10s} {n:4d} {pnl:+10.4f} {win:>6s} {med:>8s}".format(
                day=row["day"],
                n=row["n"],
                pnl=row["pnl"],
                win=row_win,
                med=_pct(row["median"]),
            )
        )
    if not cases["days"]:
        lines.append("(no trades yet)")

    lines.append("")
    if cases["tripwires"]:
        for severity, text in cases["tripwires"]:
            lines.append(f"{severity:5s} {text}")
    else:
        lines.append("OK    no tripwire fired")
    if any(sev == "HARD" for sev, _ in cases["tripwires"]):
        lines.append("")
        lines.append("STOP  a hard tripwire fired: freeze the sample and write NOTE.md")
    return "\n".join(lines)


def telegram_credentials(env_path: Path) -> tuple[str, str] | None:
    """Return ``(token, chat_id)`` from an ``.env`` file, or None.

    The monitor never prints either value; a missing credential simply means
    ``--notify`` is a no-op with a warning.
    """
    if not env_path.exists():
        return None
    values: dict[str, str] = {}
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    token = values.get("TELEGRAM_BOT_TOKEN")
    chat = values.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return None
    return token, chat


def format_telegram(cases: dict[str, Any], run_dir: Path) -> str:
    def pct(value: float | None) -> str:
        return "n/a" if value is None else f"{value * 100:+.1f}%"

    def ratio(value: float | None) -> str:
        return "inf" if value is None else f"{value:.2f}"

    hard = [text for sev, text in cases["tripwires"] if sev == "HARD"]
    watch = [text for sev, text in cases["tripwires"] if sev == "WATCH"]
    icon = "🔴" if hard else ("🟡" if watch else "🟢")
    win = "n/a" if cases["win"] is None else f"{cases['win'] * 100:.1f}%"
    reject = (
        "n/a"
        if cases["gate_reject"] is None
        else f"{cases['gate_reject'] * 100:.1f}%"
    )
    lines = [
        f"📊 *v8 regime* · `{run_dir.name}`",
        f"closed {cases['closed']} · open {cases['open']} · "
        f"{cases['pnl']:+.4f} SOL · PF {ratio(cases['profit_factor'])} · {win}",
        f"median {pct(cases['median'])} vs break-even {pct(cases['break_even'])} · "
        f"crash {pct(cases['crash'])}",
        f"gate rejects {reject} · exit quote {pct(cases['exit_gap'])}",
        f"{icon} " + ("; ".join(hard + watch) if hard or watch else "no tripwire"),
    ]
    return "\n".join(lines)


def send_telegram(token: str, chat_id: str, text: str, timeout: float = 15.0) -> bool:
    """Best-effort send. Never raises: a Telegram outage must not fail a report."""
    import urllib.parse
    import urllib.request

    payload = urllib.parse.urlencode(
        {"chat_id": chat_id, "text": text, "parse_mode": "Markdown"}
    ).encode()
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    try:
        with urllib.request.urlopen(url, payload, timeout=timeout) as response:
            return 200 <= response.status < 300
    except Exception as exc:  # noqa: BLE001 - report path must not raise
        print(f"telegram send failed: {type(exc).__name__}", file=sys.stderr)
        return False


def default_run_dir() -> Path | None:
    paper = REPO_ROOT / "output" / "paper"
    if not paper.is_dir():
        return None
    candidates = sorted(
        (p for p in paper.glob("stream_migrate_*") if p.is_dir()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    return candidates[0] if candidates else None


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--run-dir",
        type=Path,
        help="run directory (default: newest output/paper/stream_migrate_*)",
    )
    parser.add_argument("--fee", type=float, default=0.0125, help="fee per side")
    parser.add_argument(
        "--notional-sol", type=float, default=0.1, help="notional per trade"
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument(
        "--notify",
        action="store_true",
        help="also send the short line to Telegram (TELEGRAM_* from .env)",
    )
    parser.add_argument(
        "--notify-env",
        type=Path,
        default=REPO_ROOT / ".env",
        help="env file with TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run_dir = args.run_dir or default_run_dir()
    if run_dir is None or not run_dir.is_dir():
        print(f"no run directory found: {run_dir}", file=sys.stderr)
        return 2

    cases = summarise(run_dir, args.fee, args.notional_sol)
    if args.json:
        print(json.dumps({**cases, "run": run_dir.name}, indent=1, default=str))
    else:
        print(render(cases, run_dir))
    if args.notify:
        credentials = telegram_credentials(args.notify_env)
        if credentials is None:
            print(
                f"--notify: no credentials in {args.notify_env}",
                file=sys.stderr,
            )
        elif not send_telegram(*credentials, format_telegram(cases, run_dir)):
            print("--notify: delivery failed (report still printed)", file=sys.stderr)
    return 1 if any(sev == "HARD" for sev, _ in cases["tripwires"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
