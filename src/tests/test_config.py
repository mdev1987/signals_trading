"""Tests for environment-driven lane settings.

Pins the mapping (``--foo-bar`` <-> ``LANE_FOO_BAR``), the precedence (a CLI
flag beats the environment), and that strategy settings survive the move out of
the command line.
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from config import (  # noqa: E402
    apply_env_defaults,
    env_name,
    is_bool_action,
    read_env_file,
)
from stream_migrate_lane import build_parser, lane_config_from_args  # noqa: E402


class EnvNameTests(unittest.TestCase):
    def test_flag_to_env_name(self) -> None:
        self.assertEqual(env_name("--notional-sol"), "LANE_NOTIONAL_SOL")
        self.assertEqual(env_name("--allowed-pools"), "LANE_ALLOWED_POOLS")
        self.assertEqual(env_name("max-open"), "LANE_MAX_OPEN")


class ReadEnvFileTests(unittest.TestCase):
    def test_quotes_and_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                'A="1"\nexport B=2\nC=plain\n', encoding="utf-8"
            )
            env = read_env_file(path)
        self.assertEqual(env, {"A": "1", "B": "2", "C": "plain"})

    def test_missing_file_is_empty(self) -> None:
        self.assertEqual(read_env_file(Path("/nope/.env")), {})

    def test_malformed_line_is_dropped(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text(
                'GOOD=1\nBAD="unterminated\nAFTER=2\n', encoding="utf-8"
            )
            env = read_env_file(path)
        self.assertEqual(env.get("GOOD"), "1")
        self.assertEqual(env.get("AFTER"), "2")
        self.assertNotIn("BAD", env)

    def test_interpolation_is_off(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            path.write_text("A=1\nB=${A}x\n", encoding="utf-8")
            env = read_env_file(path)
        self.assertEqual(env["B"], "${A}x")


class ApplyEnvDefaultsTests(unittest.TestCase):
    def _parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser()
        parser.add_argument("--notional-sol", type=float, default=0.1)
        parser.add_argument("--max-open", type=int, default=10)
        parser.add_argument("--entry-impact-fallback", action="store_true")
        parser.add_argument(
            "--notify", action=argparse.BooleanOptionalAction, default=True
        )
        parser.add_argument("--run-dir", type=Path, default=Path("x"))
        return parser

    def test_env_sets_typed_defaults(self) -> None:
        parser = self._parser()
        apply_env_defaults(
            parser,
            {
                "LANE_NOTIONAL_SOL": "0.2",
                "LANE_MAX_OPEN": "3",
                "LANE_ENTRY_IMPACT_FALLBACK": "1",
                "LANE_NOTIFY": "false",
                "LANE_RUN_DIR": "/tmp/sample",
            },
        )
        ns = parser.parse_args([])
        self.assertEqual(ns.notional_sol, 0.2)
        self.assertIsInstance(ns.notional_sol, float)
        self.assertEqual(ns.max_open, 3)
        self.assertTrue(ns.entry_impact_fallback)
        self.assertFalse(ns.notify)
        self.assertEqual(ns.run_dir, Path("/tmp/sample"))

    def test_cli_flag_beats_the_environment(self) -> None:
        parser = self._parser()
        apply_env_defaults(parser, {"LANE_NOTIONAL_SOL": "0.2"})
        self.assertEqual(parser.parse_args(["--notional-sol", "0.1"]).notional_sol, 0.1)

    def test_unknown_bool_value_is_ignored(self) -> None:
        parser = self._parser()
        apply_env_defaults(parser, {"LANE_ENTRY_IMPACT_FALLBACK": "maybe"})
        self.assertFalse(parser.parse_args([]).entry_impact_fallback)

    def test_skipped_flags_are_not_read(self) -> None:
        parser = self._parser()
        applied = apply_env_defaults(parser, {"LANE_RUN_DIR": "/tmp/x"})
        # run-dir is allowed; mode/preset/etc are not even defined here, so the
        # important part is that the mapping returns what it applied.
        self.assertIn("run_dir", applied)

    def test_is_bool_action(self) -> None:
        parser = self._parser()
        actions = {a.dest: a for a in parser._actions}
        self.assertTrue(is_bool_action(actions["entry_impact_fallback"]))
        self.assertTrue(is_bool_action(actions["notify"]))
        self.assertFalse(is_bool_action(actions["notional_sol"]))


class LaneParserEnvTests(unittest.TestCase):
    """The real lane parser resolves the same strategy from the environment."""

    ENV = {
        "LANE_MIN_LIQUIDITY_SOL": "30",
        "LANE_ALLOWED_POOLS": "pump-amm",
        "LANE_HORIZON_S": "30",
        "LANE_ENTRY_DEADLINE_MS": "150",
        "LANE_MIN_FIRST_PRINT_SOL": "0.5",
        "LANE_NOTIONAL_SOL": "0.2",
        "LANE_MAX_OPEN": "10",
        "LANE_MAX_ENTRY_PRICE_IMPACT_PCT": "25",
        "LANE_MAX_ENTRY_PRICE_GAP": "3",
        "LANE_ENTRY_IMPACT_FALLBACK": "1",
        "LANE_LIVE_RECLAIM_ATA_RENT": "1",
        "LANE_CABALSPY_SAMPLE": "0",
        "LANE_RUN_DIR": "/tmp/does-not-matter",
    }

    def test_strategy_resolves_from_env(self) -> None:
        args = build_parser(self.ENV).parse_args([])
        config = lane_config_from_args(args)
        self.assertEqual(config.notional_sol, 0.2)
        self.assertEqual(config.horizon_ms, 30_000)
        self.assertEqual(config.entry_deadline_ms, 150)
        self.assertEqual(config.min_first_print_sol, 0.5)
        self.assertEqual(config.allowed_pools, frozenset({"pump-amm"}))
        self.assertEqual(config.max_entry_price_impact_pct, 25.0)
        self.assertEqual(config.max_entry_price_gap, 3.0)
        self.assertTrue(config.entry_impact_fallback)
        self.assertTrue(config.live_reclaim_ata_rent)
        self.assertEqual(config.cabalspy_sample, 0.0)

    def test_mode_and_preset_are_not_read_from_env(self) -> None:
        args = build_parser(
            {"LANE_MODE": "live", "LANE_PRESET": "canary-v8"}
        ).parse_args([])
        self.assertEqual(args.mode, "paper")
        self.assertIsNone(args.preset)


if __name__ == "__main__":
    unittest.main()
