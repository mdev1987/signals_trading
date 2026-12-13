"""Pin the deployed lane definition in ``oxfile.toml``.

The pre-registration in ``docs/V8_FIRST_PRINT_PREREGISTRATION.md`` says v8 keeps
every v6 rule and adds one: the mint is abandoned when its first qualifying BUY
print is below 0.5 SOL. This test fails if the tracked app definition drifts
from that contract.
"""

from __future__ import annotations

import shlex
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _app() -> dict:
    with (ROOT / "oxfile.toml").open("rb") as handle:
        payload = tomllib.load(handle)
    apps = [app for app in payload["apps"] if app["name"] == "stream-migrate"]
    if len(apps) != 1:
        raise AssertionError("expected exactly one stream-migrate app")
    return apps[0]


def _flags(app: dict) -> dict[str, str]:
    argv = shlex.split(app["command"])
    flags: dict[str, str] = {}
    for index, token in enumerate(argv[:-1]):
        if token.startswith("--"):
            flags[token] = argv[index + 1]
    return flags


class OxfileLaneTests(unittest.TestCase):
    def test_v6_holds_for_thirty_seconds(self) -> None:
        flags = _flags(_app())
        self.assertEqual(flags["--horizon-s"], "30")

    def test_v6_uses_its_clean_run_directory(self) -> None:
        flags = _flags(_app())
        self.assertEqual(
            Path(flags["--run-dir"]).name,
            "stream_migrate_v8_directentry_20261213",
        )

    def test_v8_gate_is_deployed(self) -> None:
        flags = _flags(_app())
        self.assertEqual(flags["--min-first-print-sol"], "0.5")
        self.assertEqual(flags["--notional-sol"], "0.5")

    def test_directentry_fallback_and_rent_reclaim_are_deployed(self) -> None:
        flags = _flags(_app())
        # Both are present as bare boolean flags (no value token).
        command = _app()["command"]
        self.assertIn("--entry-impact-fallback", command)
        self.assertIn("--live-reclaim-ata-rent", command)

    def test_v6_trades_only_pump_amm(self) -> None:
        flags = _flags(_app())
        self.assertEqual(flags["--allowed-pools"], "pump-amm")

    def test_v6_keeps_the_150_ms_entry_deadline(self) -> None:
        flags = _flags(_app())
        self.assertEqual(flags["--entry-deadline-ms"], "150")
        # The quote window stays at v5's 5 s; it must outlive the print
        # deadline so a slow Jupiter quote cannot erase a fast print.
        self.assertEqual(flags["--entry-window-ms"], "5000")
        self.assertEqual(flags["--min-notional-sol"], "0.01")

    def test_v6_keeps_the_v3_entry_guards_and_costs(self) -> None:
        flags = _flags(_app())
        self.assertEqual(flags["--max-entry-price-impact-pct"], "25")
        self.assertEqual(flags["--max-entry-price-gap"], "3")
        self.assertEqual(flags["--min-liquidity-sol"], "30")
        self.assertEqual(flags["--notional-sol"], "0.5")
        self.assertEqual(flags["--fee"], "0.0125")
        self.assertEqual(flags["--freshness-ms"], "60000")

    def test_lane_is_paper_only(self) -> None:
        self.assertNotIn("--mode", _flags(_app()))


if __name__ == "__main__":
    unittest.main()
