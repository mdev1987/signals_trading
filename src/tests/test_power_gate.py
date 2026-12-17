"""Tests for sequential power reporting and blocked uncertainty."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from power_gate import (  # noqa: E402
    MIN_RELIABLE_BLOCKS,
    block_bootstrap,
    block_id,
    evaluate_sequential,
    main,
    plan_sample_size,
)

DAY1_MS = 1_797_170_000_000  # 2026-12-13-ish
DAY2_MS = DAY1_MS + 86_400_000


def _trade(entry_ts: int, pnl: float, **extra) -> dict:
    row = {"entry_ts": entry_ts, "pnl_sol": pnl, "mint": "M"}
    row.update(extra)
    return row


class PowerGateTests(unittest.TestCase):
    def test_mme_is_required_and_never_inferred_from_sample(self) -> None:
        trades = [_trade(DAY1_MS, 0.1), _trade(DAY2_MS, 0.2)]
        with self.assertRaises(ValueError):
            evaluate_sequential(trades, mme_sol=None, planned_n=300)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            evaluate_sequential(trades, mme_sol=float("nan"), planned_n=300)
        result = evaluate_sequential(
            trades,
            mme_sol=0.05,
            planned_n=300,
            resamples=50,
        )
        self.assertEqual(
            result["mme_source"], "explicit_pre_registered_argument"
        )
        self.assertFalse(result["mme_taken_from_in_sample_mean"])
        self.assertEqual(result["minimum_meaningful_effect_sol"], 0.05)

    def test_day_blocked_bootstrap_is_deterministic_and_valid(self) -> None:
        trades = [
            _trade(DAY1_MS, 0.01),
            _trade(DAY1_MS + 1000, 0.02),
            _trade(DAY2_MS, 0.03),
            _trade(DAY2_MS + 1000, -0.01),
        ]
        a = evaluate_sequential(
            trades,
            mme_sol=0.005,
            planned_n=8,
            resamples=1000,
            seed=7,
        )
        b = evaluate_sequential(
            trades,
            mme_sol=0.005,
            planned_n=8,
            resamples=1000,
            seed=7,
        )
        self.assertEqual(a, b)
        self.assertTrue(a["blocked_uncertainty_valid"])
        self.assertEqual(a["block_count"], 2)
        self.assertEqual(len(a["blocks"]), 2)
        unc = a["blocked_uncertainty"]
        self.assertEqual(unc["block_count"], 2)
        self.assertGreater(unc["se"], 0)
        self.assertLessEqual(unc["mean_ci90"][0], a["sample"]["mean_sol"])
        self.assertGreaterEqual(unc["mean_ci90"][1], a["sample"]["mean_sol"])
        self.assertAlmostEqual(a["information_fraction"], 0.5)
        # O'Brien-Fleming-style boundary at half information is
        # z_alpha / sqrt(0.5), tighter than at full information.
        expected_z_alpha = 1.6448536269514722
        self.assertAlmostEqual(
            a["sequential"]["z_alpha"], expected_z_alpha, places=6
        )
        self.assertAlmostEqual(
            a["sequential"]["boundary_at_information_fraction"],
            expected_z_alpha / (0.5 ** 0.5),
            places=6,
        )
        self.assertIn("not an edge declaration", a["interpretation"])
        self.assertIn("pre-registered", a["interpretation"])
        self.assertFalse(a["sequential"]["exact_type_i_error_control"])
        self.assertIn("not an exact", a["sequential"]["boundary_caveat"])

    def test_one_block_withholds_sequential_estimate(self) -> None:
        trades = [_trade(DAY1_MS, 0.01), _trade(DAY1_MS + 500, 0.02)]
        result = evaluate_sequential(
            trades,
            mme_sol=0.0,
            planned_n=300,
            resamples=100,
        )
        self.assertFalse(result["blocked_uncertainty_valid"])
        self.assertEqual(result["block_count"], 1)
        self.assertIsNone(result["sequential"]["z_vs_mme"])
        self.assertIsNone(result["sequential"]["crossed"])
        self.assertEqual(
            result["sequential"]["status"],
            "insufficient_blocks_no_sequential_estimate",
        )

    def test_strong_positive_sample_crosses_boundary_above_mme(self) -> None:
        trades = [
            _trade(DAY1_MS, 0.050),
            _trade(DAY1_MS + 1000, 0.055),
            _trade(DAY2_MS, 0.052),
            _trade(DAY2_MS + 1000, 0.049),
            _trade(DAY2_MS + 2000, 0.051),
        ]
        result = evaluate_sequential(
            trades,
            mme_sol=0.01,
            planned_n=5,
            resamples=1000,
        )
        self.assertTrue(result["blocked_uncertainty_valid"])
        self.assertGreater(result["sequential"]["z_vs_mme"], 1.0)
        self.assertTrue(result["sequential"]["crossed"])
        self.assertTrue(
            result["sequential"]["status"].startswith(
                "sequential_boundary_crossed"
            )
        )
        self.assertAlmostEqual(result["information_fraction"], 1.0)
        self.assertAlmostEqual(
            result["sequential"]["boundary_at_information_fraction"],
            result["sequential"]["z_alpha"],
        )

    def test_regime_blocking_and_cli_fail_closed(self) -> None:
        self.assertEqual(
            block_id({"entry_ts": DAY1_MS, "regime": "hot"}, "regime"), "hot"
        )
        self.assertEqual(
            block_id({"entry_ts": DAY1_MS}, "regime"), "unknown"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trades.jsonl"
            path.write_text(
                json.dumps(_trade(DAY1_MS, 0.01))
                + "\n"
                + json.dumps(_trade(DAY2_MS, 0.02))
                + "\n",
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit) as cm:
                main(["--trades", str(path)])
            self.assertEqual(cm.exception.code, 2)
            import contextlib
            import io

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = main(
                    [
                        "--trades",
                        str(path),
                        "--mme-sol",
                        "0.005",
                        "--resamples",
                        "100",
                        "--json",
                    ]
                )
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["n"], 2)
        self.assertEqual(payload["minimum_meaningful_effect_sol"], 0.005)

    def test_two_blocks_are_marked_preliminary(self) -> None:
        trades = [
            _trade(DAY1_MS, 0.01),
            _trade(DAY1_MS + 1000, 0.02),
            _trade(DAY2_MS, 0.03),
            _trade(DAY2_MS + 1000, -0.01),
        ]
        result = evaluate_sequential(
            trades,
            mme_sol=0.005,
            planned_n=8,
            resamples=100,
        )
        self.assertTrue(result["blocked_uncertainty_valid"])
        self.assertTrue(result["blocked_uncertainty_preliminary"])
        self.assertEqual(
            result["blocked_inference_quality"], "preliminary_low_block_count"
        )
        self.assertFalse(
            result["blocked_uncertainty_reliable_for_consequential_decisions"]
        )
        self.assertTrue(result["blocked_uncertainty"]["preliminary"])
        self.assertFalse(
            result["blocked_uncertainty"][
                "reliable_for_consequential_decisions"
            ]
        )
        self.assertEqual(
            result["blocked_uncertainty"]["minimum_reliable_blocks"],
            MIN_RELIABLE_BLOCKS,
        )
        self.assertTrue(result["sequential"]["preliminary"])
        self.assertFalse(result["sequential"]["consequential_decision_eligible"])
        self.assertIn("preliminary", result["interpretation"])

    def test_enough_day_blocks_clear_preliminary_flag(self) -> None:
        trades = [
            _trade(DAY1_MS + i * 86_400_000, 0.01 + 0.001 * i)
            for i in range(MIN_RELIABLE_BLOCKS)
        ]
        result = evaluate_sequential(
            trades,
            mme_sol=0.005,
            planned_n=30,
            resamples=100,
        )
        self.assertEqual(result["block_count"], MIN_RELIABLE_BLOCKS)
        self.assertEqual(
            result["blocked_inference_quality"], "adequate_block_count"
        )
        self.assertFalse(result["blocked_uncertainty_preliminary"])
        self.assertTrue(
            result["blocked_uncertainty_reliable_for_consequential_decisions"]
        )
        self.assertFalse(result["sequential"]["preliminary"])
        self.assertTrue(result["sequential"]["consequential_decision_eligible"])

    def test_sample_size_planner_uses_power_alpha_and_dependence(self) -> None:
        plan = plan_sample_size(
            sigma_sol=0.05,
            mme_sol=0.01,
            alpha=0.05,
            power=0.80,
            sides=1,
            design_effect=1.0,
        )
        z_alpha = 1.6448536269514722
        z_power = 0.8416212335729143
        expected = ((z_alpha + z_power) * 0.05 / 0.01) ** 2
        self.assertEqual(plan["independent_n"], int(expected) + 1)
        self.assertEqual(plan["planned_n"], plan["independent_n"])
        self.assertFalse(plan["uses_observed_sample_mean"])
        self.assertAlmostEqual(
            plan["simple_approx_n"], (2.0 * 0.05 / 0.01) ** 2
        )
        dependent = plan_sample_size(
            sigma_sol=0.05,
            mme_sol=0.01,
            alpha=0.05,
            power=0.80,
            sides=1,
            design_effect=2.5,
        )
        self.assertEqual(
            dependent["planned_n"],
            int(expected * 2.5) + 1,
        )
        two_sided = plan_sample_size(
            sigma_sol=0.05,
            mme_sol=0.01,
            alpha=0.05,
            power=0.80,
            sides=2,
            design_effect=1.0,
        )
        self.assertGreater(two_sided["planned_n"], plan["planned_n"])
        higher_power = plan_sample_size(
            sigma_sol=0.05,
            mme_sol=0.01,
            power=0.95,
        )
        self.assertGreater(higher_power["planned_n"], plan["planned_n"])
        for kwargs in (
            {"sigma_sol": 0.0, "mme_sol": 0.01},
            {"sigma_sol": 0.05, "mme_sol": 0.0},
            {"sigma_sol": 0.05, "mme_sol": 0.01, "alpha": 0.6},
            {"sigma_sol": 0.05, "mme_sol": 0.01, "power": 1.0},
            {"sigma_sol": 0.05, "mme_sol": 0.01, "sides": 3},
            {"sigma_sol": 0.05, "mme_sol": 0.01, "design_effect": 0.8},
        ):
            with self.assertRaises(ValueError):
                plan_sample_size(**kwargs)  # type: ignore[arg-type]

    def test_planner_cli_runs_without_trades(self) -> None:
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = main(
                [
                    "--mme-sol",
                    "0.01",
                    "--plan-sigma-sol",
                    "0.05",
                    "--plan-design-effect",
                    "1.5",
                    "--json",
                ]
            )
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["record_kind"], "pre_registration_sample_size_plan")
        self.assertEqual(payload["design_effect"], 1.5)
        self.assertGreater(payload["planned_n"], payload["independent_n"])

    def test_bootstrap_without_blocks_is_invalid(self) -> None:
        out = block_bootstrap({"only": [0.1, 0.2]})
        self.assertFalse(out["valid"])
        self.assertEqual(out["block_count"], 1)


if __name__ == "__main__":
    unittest.main()
