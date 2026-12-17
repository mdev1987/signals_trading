"""Tests for fee-tier and quote-accounting reconciliation."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1]
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from fee_quote_reconcile import (  # noqa: E402
    CANONICAL_420_1470_FEE,
    CANONICAL_LT_420_FEE,
    main,
    reconcile,
    _table_label,
)


def _trade(
    mint: str,
    mcap: float,
    pnl: float,
    *,
    pool_id: str | None = "POOL-A",
    fee: float | None = 0.0125,
) -> dict:
    row = {
        "mint": mint,
        "entry_ts": 1000,
        "trigger_ts": 900,
        "entry_px": 1.0,
        "exit_px": 2.0,
        "exit_ts": 31000,
        "pnl_sol": pnl,
        "return_pct": 1.0,
        "pool": "pump-amm",
        "mcap_sol": mcap,
    }
    if pool_id is not None:
        row["migration_pool_id"] = pool_id
    if fee is not None:
        row["migration_pool_fee_rate"] = fee
    return row


def _quote(
    kind: str,
    mint: str,
    *,
    out_amount: int | None = None,
    ok: bool = True,
    price_sol: float | None = None,
    quote_pnl_sol: float | None = None,
    pool_id: str = "POOL-A",
    route_amm: str = "POOL-A",
    fee_rate: float = 0.0125,
) -> dict:
    row: dict = {
        "kind": kind,
        "mint": mint,
        "entry_ts": 1000,
        "notional_sol": 0.2,
        "ok": ok,
        "price_sol": price_sol,
    }
    if out_amount is not None:
        row["out_amount"] = out_amount
    if quote_pnl_sol is not None:
        row["quote_pnl_sol"] = quote_pnl_sol
    if kind != "entry":
        row["route_plan"] = [{"label": "Pump.fun AMM", "amm": route_amm}]
        row["direct"] = {
            "ok": True,
            "pool": "pump-amm",
            "pool_id": pool_id,
            "token_reserve": 1_000_000_000.0,
            "quote_reserve": 100.0,
            "fee_rate": fee_rate,
            "pool_fee_rate": fee_rate,
        }
    return row


class FeeQuoteReconcileTests(unittest.TestCase):
    def test_labels_quote_accounting_separately(self) -> None:
        trades = [
            _trade("M1", 200.0, 0.05),
            _trade("M2", 1000.0, -0.02, pool_id="POOL-B", fee=0.012),
        ]
        quotes = [
            _quote("entry", "M1", price_sol=1.0),
            _quote("exit", "M1", out_amount=250_000_000, price_sol=2.0),
            _quote(
                "entry",
                "M2",
                price_sol=1.0,
                pool_id="POOL-B",
                route_amm="POOL-B",
                fee_rate=0.012,
            ),
            _quote(
                "exit",
                "M2",
                out_amount=100_000_000,
                price_sol=1.0,
                pool_id="POOL-B",
                route_amm="FOREIGN",
                fee_rate=0.012,
            ),
        ]
        result = reconcile(trades, quotes)
        self.assertEqual(result["sampled_trades"], 2)
        feed = result["accounting"]["feed_mark_with_overlay"]
        self.assertEqual(feed["n"], 2)
        self.assertAlmostEqual(feed["pnl_sol"], 0.03)
        both = result["accounting"]["both_quotes_shadow"]
        self.assertEqual(both["n"], 2)
        self.assertAlmostEqual(both["pnl_sol"], 0.05 + (-0.10))
        # Hybrid uses exit quote price over feed entry; the exit quote already
        # nets exit fees/impact, so only the entry side gets the paper overlay.
        hybrid_expected_1 = 0.2 * (2.0 * 0.9875 - 1.0)
        hybrid_expected_2 = 0.2 * (1.0 * 0.9875 - 1.0)
        hybrid = result["accounting"]["hybrid_feed_entry_jupiter_exit"]
        self.assertEqual(hybrid["n"], 2)
        self.assertAlmostEqual(
            hybrid["pnl_sol"], hybrid_expected_1 + hybrid_expected_2
        )
        self.assertTrue(hybrid["exit_cost_already_in_quote"])

    def test_fee_tiers_and_foreign_pool_classification(self) -> None:
        trades = [
            _trade("M1", 100.0, 0.0, pool_id="POOL-A", fee=0.0125),
            _trade("M2", 1000.0, 0.0, pool_id="POOL-B", fee=0.012),
            _trade("M3", 500.0, 0.0, pool_id=None, fee=0.003),
            _trade("M4", 2000.0, 0.0, pool_id="POOL-D", fee=0.003),
        ]
        quotes = [
            _quote(
                "exit",
                "M1",
                out_amount=200_000_000,
                price_sol=1.0,
                route_amm="FOREIGN",
            ),
            _quote(
                "exit",
                "M2",
                out_amount=200_000_000,
                price_sol=1.0,
                pool_id="FOREIGN-DIRECT",
                route_amm="POOL-B",
                fee_rate=0.012,
            ),
            _quote(
                "exit",
                "M3",
                out_amount=200_000_000,
                price_sol=1.0,
                pool_id="FOREIGN",
                route_amm="POOL-C",
            ),
            _quote(
                "exit",
                "M4",
                out_amount=200_000_000,
                price_sol=1.0,
                pool_id="POOL-D",
                route_amm="POOL-D",
            ),
        ]
        result = reconcile(trades, quotes)
        self.assertEqual(result["fees"]["tier_counts"]["canonical_lt_420"], 1)
        self.assertEqual(result["fees"]["tier_counts"]["canonical_420_1470"], 2)
        self.assertEqual(
            result["fees"]["tier_counts"]["canonical_above_1470_unknown"], 1
        )
        self.assertEqual(result["fees"]["label_vs_tier"]["match"], 2)
        self.assertEqual(result["fees"]["label_vs_tier"]["mismatch"], 1)
        self.assertEqual(result["fees"]["label_vs_tier"]["unknown"], 1)
        checks = result["route_provenance"]["pool_checks"]
        self.assertEqual(checks["route_matches_selected"], 2)
        self.assertEqual(checks["route_foreign"], 1)
        self.assertEqual(checks["selected_pool_unknown"], 1)
        self.assertEqual(checks["direct_match"], 2)
        self.assertEqual(checks["direct_foreign"], 1)
        self.assertEqual(checks["direct_unknown"], 1)
        self.assertEqual(result["route_provenance"]["foreign_direct_pools"], 1)
        # Reserve component is reported, never treated as a wallet debit.
        component = result["reserve_model_component"]
        self.assertEqual(component["n"], 4)
        self.assertIn("not a wallet debit", component["label"])

    def test_unknown_venues_are_not_given_noncanonical_fee(self) -> None:
        trades = [
            _trade("M1", 100.0, 0.0, fee=0.003),
            _trade("M2", 100.0, 0.0, fee=0.003),
            _trade("M3", 100.0, 0.0, fee=0.003),
        ]
        trades[0]["pool"] = "meteora-damm-v2"
        trades[1].pop("pool")
        trades[2]["pool_type"] = "non_canonical"
        result = reconcile(trades, [])
        tiers = result["fees"]["tier_counts"]
        self.assertEqual(tiers["unknown_venue"], 1)
        self.assertEqual(tiers["pool_unknown"], 1)
        self.assertEqual(tiers["non_canonical"], 1)
        # Unknown venues have no published PumpSwap expected fee tier.
        self.assertEqual(result["fees"]["label_vs_tier"]["unknown"], 2)
        self.assertEqual(result["fees"]["label_vs_tier"]["match"], 1)

    def test_multihop_routes_report_every_hop(self) -> None:
        trades = [_trade("M1", 100.0, 0.0), _trade("M2", 100.0, 0.0)]
        quotes = [
            {
                **_quote("exit", "M1", out_amount=200_000_000, price_sol=1.0),
                "route_plan": [
                    {"label": "Pump.fun AMM", "amm": "FOREIGN"},
                    {"label": "Pump.fun AMM", "amm": "POOL-A"},
                ],
            },
            {
                **_quote("exit", "M2", out_amount=200_000_000, price_sol=1.0),
                "route_plan": [
                    {"label": "Jupiter", "amm": "OTHER-1"},
                    {"label": "OKX DEX Router", "amm": "OTHER-2"},
                ],
            },
        ]
        result = reconcile(trades, quotes)
        prov = result["route_provenance"]
        self.assertEqual(prov["multi_hop_trades"], 2)
        self.assertEqual(prov["route_hop_counts"], {"2": 2})
        self.assertEqual(
            prov["route_hop_labels"],
            {
                "hop0:Jupiter": 1,
                "hop0:Pump.fun AMM": 1,
                "hop1:OKX DEX Router": 1,
                "hop1:Pump.fun AMM": 1,
            },
        )
        self.assertEqual(prov["route_plan_amms"]["FOREIGN"], 1)
        self.assertEqual(prov["route_plan_amms"]["POOL-A"], 1)
        self.assertEqual(prov["route_plan_amms"]["OTHER-1"], 1)
        self.assertEqual(prov["route_plan_amms"]["OTHER-2"], 1)
        checks = prov["pool_checks"]
        self.assertEqual(checks["route_includes_selected_with_others"], 1)
        self.assertEqual(checks["route_foreign"], 1)
        self.assertNotIn("route_matches_selected", checks)

    def test_missing_quote_is_counted_not_guessed(self) -> None:
        result = reconcile(
            [_trade("M1", 200.0, 0.01, fee=None)],
            [],
        )
        self.assertEqual(result["accounting"]["both_quotes_shadow"]["n"], 0)
        self.assertEqual(result["accounting"]["hybrid_feed_entry_jupiter_exit"]["n"], 0)
        self.assertEqual(result["fees"]["label_vs_tier"]["unknown"], 1)
        self.assertEqual(result["route_provenance"]["route_counts"]["no_route_plan"], 1)

    def test_first_filter_matches_checkpoint_subset(self) -> None:
        trades = [_trade("M1", 200.0, 0.05), _trade("M2", 200.0, -0.02)]
        quotes = [
            _quote("exit", "M1", out_amount=250_000_000, price_sol=2.0),
            _quote("exit", "M2", out_amount=100_000_000, price_sol=2.0),
        ]
        result = reconcile(trades, quotes, first=1)
        self.assertEqual(result["sampled_trades"], 1)
        self.assertEqual(result["accounting"]["feed_mark_with_overlay"]["n"], 1)
        self.assertAlmostEqual(
            result["accounting"]["both_quotes_shadow"]["pnl_sol"], 0.05
        )

    def test_table_labels(self) -> None:
        self.assertEqual(_table_label("pump-amm", 419.9), "canonical_lt_420")
        self.assertEqual(_table_label("pump-amm", 420.0), "canonical_420_1470")
        self.assertEqual(
            _table_label("pump-amm", 1469.9), "canonical_420_1470"
        )
        self.assertEqual(
            _table_label("meteora-damm-v2", 10.0), "unknown_venue"
        )
        self.assertEqual(_table_label(None, 10.0), "pool_unknown")
        self.assertEqual(_table_label("", 10.0), "pool_unknown")
        self.assertEqual(
            _table_label("pump-amm", 100.0, pool_type="non_canonical"),
            "non_canonical",
        )
        self.assertEqual(
            _table_label("pump-amm", 100.0, pool_type="weird"),
            "unknown_venue",
        )
        self.assertEqual(_table_label("pump-amm", None), "canonical_mcap_unknown")

    def test_cli_prints_accounting(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            (run / "trades.jsonl").write_text(
                json.dumps(_trade("M1", 200.0, 0.05)) + "\n", encoding="utf-8"
            )
            (run / "quotes.jsonl").write_text(
                json.dumps(
                    _quote("exit", "M1", out_amount=250_000_000, price_sol=2.0)
                )
                + "\n",
                encoding="utf-8",
            )
            import contextlib
            import io

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = main(["--run-dir", str(run), "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["sampled_trades"], 1)


if __name__ == "__main__":
    unittest.main()
