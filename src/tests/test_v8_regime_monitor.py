"""Tests for the read-only v8 regime monitor.

These pin the reporting contract, not a strategy result: the monitor must
reproduce the ledger numbers from ``trades.jsonl``, and it must fire the
pre-registered falsification tripwires at the documented thresholds only.
"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from v8_regime_monitor import (  # noqa: E402
    break_even_gross,
    evaluate_tripwires,
    main,
    render,
    summarise,
)

DAY = 86_400_000


def trade(
    *,
    day: int = 0,
    return_pct: float = 0.10,
    pnl: float = 0.005,
    depth: float = 68.0,
    first_print: float = 1.0,
    mint: str | None = None,
    exit_px: float = 1.1,
) -> dict:
    return {
        "mint": mint or f"mint{day}-{return_pct}",
        "entry_ts": 1_796_000_000_000 + day * DAY,
        "exit_ts": 1_796_000_030_000 + day * DAY,
        "entry_px": 1.0,
        "exit_px": exit_px,
        "return_pct": return_pct,
        "pnl_sol": pnl,
        "liquidity_sol": depth,
        "entry_notional_sol": first_print,
        "pool": "pump-amm",
        "exit_reason": "horizon",
    }


def write_run(
    root: Path,
    trades: list[dict],
    *,
    quotes: list[dict] | None = None,
    skips: dict[str, int] | None = None,
    first_print_accepted: int | None = None,
) -> Path:
    run = root / "stream_migrate_test"
    run.mkdir(parents=True)
    with (run / "trades.jsonl").open("w") as handle:
        for row in trades:
            handle.write(json.dumps(row) + "\n")
    if quotes:
        with (run / "quotes.jsonl").open("w") as handle:
            for row in quotes:
                handle.write(json.dumps(row) + "\n")
    stats: dict = {
        "closed": len(trades),
        "open": 0,
        "skips": skips or {},
    }
    if first_print_accepted is not None:
        stats["first_print_accepted"] = first_print_accepted
    (run / "summary.json").write_text(
        json.dumps(
            {
                "rule": "test",
                "mode": "paper",
                "config": {"fee": 0.0125, "notional_sol": 0.1},
                "stats": stats,
            }
        )
    )
    return run


class SummariseTests(unittest.TestCase):
    def test_unreadable_summary_falls_back_instead_of_crashing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), [trade(day=0, return_pct=0.10, pnl=0.005)])
            # An OSError (here, a directory where the file should be) must not
            # kill the monitor; it should use the CLI defaults.
            (run / "summary.json").unlink()
            (run / "summary.json").mkdir()
            cases = summarise(run, 0.0125, 0.1)
        self.assertEqual(cases["closed"], 1)

    def test_ledger_numbers_match_the_trade_rows(self) -> None:
        trades = [
            trade(day=0, return_pct=0.10, pnl=0.005),
            trade(day=0, return_pct=-0.02, pnl=-0.001),
            trade(day=1, return_pct=0.20, pnl=0.010),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), trades)
            cases = summarise(run, 0.0125, 0.1)

        self.assertEqual(cases["closed"], 3)
        self.assertAlmostEqual(cases["pnl"], 0.014)
        self.assertAlmostEqual(cases["win"], 2 / 3)
        self.assertAlmostEqual(cases["median"], 0.10)
        self.assertAlmostEqual(cases["profit_factor"], 0.015 / 0.001)
        self.assertEqual([d["day"] for d in cases["days"]], ["2026-11-30", "2026-12-01"])

    def test_gate_reject_uses_accepted_first_prints(self) -> None:
        # 192 candidates passed the gate but failed a Jupiter entry check.
        # Those must stay in the denominator; only the gate sees the gate.
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(
                Path(tmp),
                [trade()],
                skips={"first_print_too_small": 363},
                first_print_accepted=545,
            )
            cases = summarise(run, 0.0125, 0.1)
        self.assertAlmostEqual(cases["gate_reject"], 363 / (363 + 545))

    def test_gate_reject_falls_back_to_closed_for_legacy_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(
                Path(tmp),
                [trade()],
                skips={"first_print_too_small": 363},
            )
            cases = summarise(run, 0.0125, 0.1)
        self.assertAlmostEqual(cases["gate_reject"], 363 / (363 + 1))

    def test_config_overrides_the_cli_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), [trade(depth=100.0)])
            cases = summarise(run, fee=0.5, notional_sol=9.0)
        # fee and notional come from summary.json, not the CLI defaults
        self.assertAlmostEqual(cases["fee"], 0.0125)
        self.assertAlmostEqual(cases["notional_sol"], 0.1)
        self.assertAlmostEqual(cases["break_even"], break_even_gross(0.0125, 0.1, 100.0))

    def test_empty_run_is_not_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), [])
            cases = summarise(run, 0.0125, 0.1)
        self.assertEqual(cases["closed"], 0)
        self.assertIsNone(cases["median"])
        self.assertIsNone(cases["crash"])
        self.assertIn("no trades yet", render(cases, run))

    def test_exit_gap_uses_matched_quotes(self) -> None:
        rows = [trade(mint="a", exit_px=1.0, return_pct=0.0, pnl=0.0)]
        quotes = [
            {"kind": "exit", "ok": True, "price_sol": 0.9, "mint": "a",
             "entry_ts": rows[0]["entry_ts"]},
            {"kind": "exit", "ok": False, "mint": "a", "entry_ts": rows[0]["entry_ts"]},
            {"kind": "entry", "ok": True, "price_sol": 0.1, "mint": "a",
             "entry_ts": rows[0]["entry_ts"]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), rows, quotes=quotes)
            cases = summarise(run, 0.0125, 0.1)
        self.assertAlmostEqual(cases["exit_gap"], -0.10)


class TripwireTests(unittest.TestCase):
    def test_crash_tripwire_is_hard_from_300_trades(self) -> None:
        cases = {"closed": 300, "crash": 0.0267, "profit_factor": 2.0,
                 "gate_reject": 0.5, "median": 0.10, "break_even": 0.02,
                 "exit_gap": -0.01}
        fired = evaluate_tripwires(cases)
        self.assertTrue(any(sev == "HARD" and "crash" in msg for sev, msg in fired))

    def test_crash_tripwire_waits_for_the_sample_size(self) -> None:
        cases = {"closed": 299, "crash": 0.10, "profit_factor": 2.0,
                 "gate_reject": 0.5, "median": 0.10, "break_even": 0.02,
                 "exit_gap": None}
        self.assertEqual(evaluate_tripwires(cases), [])

    def test_profit_factor_tripwire_needs_one_thousand(self) -> None:
        base = {"crash": 0.0, "gate_reject": 0.5, "median": 0.10,
                "break_even": 0.02, "exit_gap": None}
        self.assertTrue(
            any(
                sev == "HARD"
                for sev, _ in evaluate_tripwires(
                    {**base, "closed": 1_000, "profit_factor": 0.95}
                )
            )
        )
        self.assertEqual(
            evaluate_tripwires({**base, "closed": 999, "profit_factor": 0.95}), []
        )

    def test_watches_fire_without_stopping_the_lane(self) -> None:
        cases = {"closed": 100, "open": 0, "pnl": 0.5, "days": [],
                 "crash": 0.0, "profit_factor": 2.0,
                 "gate_reject": 0.96, "median": 0.01, "break_even": 0.028,
                 "exit_gap": -0.06}
        fired = evaluate_tripwires(cases)
        self.assertEqual([sev for sev, _ in fired], ["WATCH", "WATCH", "WATCH"])
        cases["tripwires"] = fired
        text = render(cases, Path("/tmp/run"))
        self.assertNotIn("STOP", text)
        self.assertIn("WATCH", text)


class CliTests(unittest.TestCase):
    def test_exit_code_one_on_hard_tripwire(self) -> None:
        crashes = [trade(return_pct=-0.70, pnl=-0.07) for _ in range(8)]
        winners = [trade(return_pct=0.10, pnl=0.005) for _ in range(292)]
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), crashes + winners)
            self.assertEqual(main(["--run-dir", str(run)]), 1)

    def test_exit_code_zero_on_a_clean_sample(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), [trade() for _ in range(50)])
            self.assertEqual(main(["--run-dir", str(run)]), 0)

    def test_missing_run_dir_exits_two(self) -> None:
        self.assertEqual(main(["--run-dir", "/nonexistent/run"]), 2)

    def test_json_mode_round_trips(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), [trade(), trade(day=1)])
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                code = main(["--run-dir", str(run), "--json"])
        payload = json.loads(buffer.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload["closed"], 2)
        self.assertEqual(payload["run"], "stream_migrate_test")


class TelegramTests(unittest.TestCase):
    def test_credentials_parse_and_ignore_comments(self) -> None:
        from v8_regime_monitor import telegram_credentials

        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text(
                "# bot\nTELEGRAM_BOT_TOKEN=\"123:abc\"\nTELEGRAM_CHAT_ID=42\n"
            )
            self.assertEqual(telegram_credentials(env), ("123:abc", "42"))

    def test_credentials_missing_chat_returns_none(self) -> None:
        from v8_regime_monitor import telegram_credentials

        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("TELEGRAM_BOT_TOKEN=123:abc\n")
            self.assertIsNone(telegram_credentials(env))
            self.assertIsNone(telegram_credentials(Path(tmp) / "absent.env"))

    def test_format_is_short_and_icon_led(self) -> None:
        from v8_regime_monitor import format_telegram

        cases = {
            "closed": 112, "open": 0, "pnl": 0.6912, "profit_factor": 4.81,
            "win": 0.884, "median": 0.099, "break_even": 0.0282, "crash": 0.0,
            "gate_reject": 0.704, "exit_gap": -0.015, "tripwires": [],
        }
        text = format_telegram(cases, Path("stream_migrate_v8_test"))
        self.assertIn("🟢", text)
        self.assertIn("closed 112", text)
        self.assertIn("median +9.9%", text)
        self.assertLess(len(text), 600)

        cases["tripwires"] = [("HARD", "crash rate 3.0% > 2.5% at 300")]
        self.assertIn("🔴", format_telegram(cases, Path("run")))
        cases["tripwires"] = [("WATCH", "exit quote -6.0% vs the feed mark")]
        self.assertIn("🟡", format_telegram(cases, Path("run")))

    def test_send_failure_never_raises(self) -> None:
        from unittest import mock

        from v8_regime_monitor import send_telegram

        with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
            self.assertFalse(send_telegram("t", "c", "text"))

    def test_notify_without_credentials_still_reports(self) -> None:
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            run = write_run(Path(tmp), [trade()])
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = main(
                    ["--run-dir", str(run), "--notify",
                     "--notify-env", str(Path(tmp) / "absent.env")]
                )
        self.assertEqual(code, 0)
        self.assertIn("no credentials", err.getvalue())
        self.assertIn("closed 1", out.getvalue())


if __name__ == "__main__":
    unittest.main()
