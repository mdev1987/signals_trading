"""Pin the deployed lane definition.

The command in ``oxfile.toml`` carries only the sample identity
(``--run-dir``); the strategy settings live in ``.env`` under ``LANE_*`` names
(see ``.env.example``) and are resolved by ``src/config.py``. This test fails if
the deployed sample, the "settings stay out of the command" rule, or the
versioned copy of the settings drifts.

The pre-registration is ``docs/DIRECTENTRY_PREREGISTRATION.md``.
"""

from __future__ import annotations

import shlex
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC_DIR = ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import read_env_file  # noqa: E402


def _app() -> dict:
    with (ROOT / "oxfile.toml").open("rb") as handle:
        payload = tomllib.load(handle)
    apps = [app for app in payload["apps"] if app["name"] == "stream-migrate"]
    if len(apps) != 1:
        raise AssertionError("expected exactly one stream-migrate app")
    return apps[0]


def _apps() -> dict[str, dict]:
    with (ROOT / "oxfile.toml").open("rb") as handle:
        payload = tomllib.load(handle)
    return {app["name"]: app for app in payload["apps"]}


def _flags(app: dict) -> dict[str, str]:
    argv = shlex.split(app["command"])
    flags: dict[str, str] = {}
    for index, token in enumerate(argv[:-1]):
        if token.startswith("--"):
            flags[token] = argv[index + 1]
    return flags


class OxfileLaneTests(unittest.TestCase):
    def test_points_at_the_deployed_sample(self) -> None:
        flags = _flags(_app())
        self.assertEqual(
            Path(flags["--run-dir"]).name,
            "stream_migrate_v8_directentry_20261213",
        )

    def test_settings_stay_out_of_the_command(self) -> None:
        command = _app()["command"]
        for flag in (
            "--horizon-s",
            "--notional-sol",
            "--allowed-pools",
            "--min-first-print-sol",
            "--max-entry-price-impact-pct",
            "--entry-impact-fallback",
        ):
            self.assertNotIn(flag, command)

    def test_lane_is_paper_only(self) -> None:
        self.assertNotIn("--mode", _flags(_app()))

    def test_firstquote_variant_is_a_separate_paper_lane(self) -> None:
        apps = _apps()
        self.assertEqual(
            set(apps), {"stream-migrate", "stream-migrate-firstquote"}
        )
        variant = apps["stream-migrate-firstquote"]
        self.assertEqual(
            Path(_flags(variant)["--run-dir"]).name,
            "stream_migrate_v8_firstquote_20261214",
        )
        # The single change lives in this app's env, not the command and not
        # the shared .env, so the parent sample keeps the v8 contract.
        self.assertEqual(
            variant["env"]["LANE_ENTRY_QUOTE_NOT_READY_RETRIES"], "0"
        )
        self.assertNotIn(
            "LANE_ENTRY_QUOTE_NOT_READY_RETRIES",
            apps["stream-migrate"]["env"],
        )
        self.assertNotIn(
            "--entry-quote-not-ready-retries", variant["command"]
        )
        self.assertNotIn("--mode", _flags(variant))

    def test_each_lane_has_its_own_run_directory(self) -> None:
        dirs = [_flags(app)["--run-dir"] for app in _apps().values()]
        self.assertEqual(len(dirs), len(set(dirs)))


class DeployedSettingsTests(unittest.TestCase):
    """The versioned ``.env.example`` carries the deployed strategy values."""

    EXPECTED = {
        "LANE_MIN_LIQUIDITY_SOL": "30",
        "LANE_ALLOWED_POOLS": "pump-amm",
        "LANE_HORIZON_S": "30",
        "LANE_FRESHNESS_MS": "60000",
        "LANE_ENTRY_WINDOW_MS": "5000",
        "LANE_ENTRY_DEADLINE_MS": "150",
        "LANE_MIN_NOTIONAL_SOL": "0.01",
        "LANE_MIN_FIRST_PRINT_SOL": "0.5",
        "LANE_NOTIONAL_SOL": "0.2",
        "LANE_FEE": "0.0125",
        "LANE_MAX_OPEN": "10",
        "LANE_CABALSPY_SAMPLE": "0",
        "LANE_QUOTE_SLIPPAGE_BPS": "50",
        "LANE_QUOTE_MAX_SLIPPAGE_BPS": "1000",
        "LANE_MAX_ENTRY_PRICE_IMPACT_PCT": "25",
        "LANE_MAX_ENTRY_PRICE_GAP": "3",
        "LANE_ENTRY_IMPACT_FALLBACK": "1",
        "LANE_ENTRY_QUOTE_NOT_READY_RETRIES": "8",
        "LANE_LIVE_RECLAIM_ATA_RENT": "1",
        "LANE_NOTIFY": "1",
        "LANE_LIVE_MAX_NOTIONAL_SOL": "0.25",
        "LANE_LIVE_MIN_SOL_RESERVE": "1.0",
        "LANE_LIVE_MAX_DAILY_LOSS_SOL": "1.0",
        "LANE_LIVE_EXIT_ALERT_ATTEMPTS": "12",
        "LANE_ENTRY_IMPACT_SOURCE": "aggregator",
    }

    def test_env_example_matches_the_deployed_strategy(self) -> None:
        env = read_env_file(ROOT / ".env.example")
        for key, value in self.EXPECTED.items():
            self.assertEqual(env.get(key), value, key)


if __name__ == "__main__":
    unittest.main()
