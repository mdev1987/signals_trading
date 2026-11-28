#!/usr/bin/env python3
"""Review losing tokens (rug losers) with Helius labels + on-chain context.

Read-only review tool. No new network calls; it joins the already-collected
artifacts (`docs/EARLY_FLOW_STUDY` flows cache + `docs/DEV_LABELS` label file)
so Helius load does not increase while reviewing. **RugCheck** could not be
reached from this environment (`api.rugcheck.pro` unresolvable), so the review is
**Helius-based on-chain context only**; no cross-check with the RugCheck API is
performed here.

Outputs: `output/losing_token_review/review.jsonl` + `summary.md`.

Examples::

    env PYTHONPATH=src .venv/bin/python src/losing_token_review.py
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

DEV_LABELS = (
    "creator", "launcher", "pool_seeder", "funded_sniper",
    "insider_transfer_recipient", "possible_lp_puller",
)

MECHANISM_NO_EARLY = "no_early_distribution"
MECHANISM_DEV = "dev_involved"


def load_labels(path: str | Path = "output/dev_labels/rug_dev_labels.jsonl") -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    with Path(path).open("r", encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line))
    return rows


def losing_from_labels(labels: list[dict[str, Any]], threshold: float = -0.90) -> list[dict[str, Any]]:
    return [row for row in labels if row.get("return_pct", 0.0) <= threshold]


def review_row(row: dict[str, Any]) -> dict[str, Any]:
    wallets = [
        {
            "wallet": w.get("wallet"),
            "labels": w.get("labels") or [],
            "confidence": w.get("confidence") or "unknown",
            "note": w.get("note") or "",
        }
        for w in row.get("dev_wallets") or []
    ]
    early15 = list(row.get("early_sellers_15s") or [])
    early60 = list(row.get("early_sellers_60s") or [])
    funded = list(row.get("funded_recipients") or [])
    insiders = list(row.get("insider_transfer_recipients") or [])
    dev_involved = any(
        DEV_LABELS[0] in (w.get("labels") or []) or
        any(label in DEV_LABELS for label in (w.get("labels") or []))
        for w in wallets
    ) if wallets else False
    mechanism = (
        MECHANISM_NO_EARLY if row.get("no_early_distribution")
        else (MECHANISM_DEV if dev_involved else "other")
    )
    return {
        "mint": row.get("mint"),
        "day": row.get("day"),
        "return_pct": row.get("return_pct"),
        "pnl_sol": row.get("pnl_sol"),
        "creator": row.get("creator"),
        "launcher": row.get("launcher"),
        "pool_seeder": row.get("pool_seeder"),
        "creation_in_window": row.get("creation_in_window"),
        "dev_wallets": wallets,
        "early_sellers_15s": early15,
        "early_sellers_60s": early60,
        "funded_recipients": funded,
        "insider_transfer_recipients": insiders,
        "no_early_distribution": row.get("no_early_distribution"),
        "possible_lp_pull": row.get("possible_lp_pull"),
        "confidence": row.get("confidence"),
        "mechanism": mechanism,
    }


def build_summary(reviews: list[dict[str, Any]]) -> dict[str, Any]:
    losing = [r for r in reviews if (r.get("return_pct") or 0.0) <= -0.90]
    return {
        "losing_tokens": len(losing),
        "mechanisms": {
            key: sum(1 for r in losing if r.get("mechanism") == key)
            for key in sorted({r.get("mechanism") or "unknown" for r in losing})
        },
        "with_dev_involvement": sum(1 for r in losing if r.get("mechanism") == MECHANISM_DEV),
        "no_early_distribution": sum(1 for r in losing if r.get("mechanism") == MECHANISM_NO_EARLY),
        "early_only": sum(1 for r in losing if r.get("mechanism") == "other"),
        "with_possible_lp_pull": sum(1 for r in losing if r.get("possible_lp_pull")),
        "dev_wallet_counts": {
            "total": sum(len(r.get("dev_wallets") or []) for r in losing),
            "unique_wallets": len({w.get("wallet") for r in losing for w in (r.get("dev_wallets") or [])}),
        },
    }


def run(labels_path: str, out_dir: Path) -> dict[str, Any]:
    labels = load_labels(labels_path)
    losing = losing_from_labels(labels)
    reviews = [review_row(row) for row in losing]
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "review.jsonl").open("w", encoding="utf-8") as handle:
        for review in sorted(reviews, key=lambda r: (r.get("day") or "", r.get("mint") or "")):
            handle.write(json.dumps(review, sort_keys=True) + "\n")
    summary = build_summary(reviews)
    (out_dir / "summary.md").write_text(
        "# Losing-token review (Helius labels)\n\n" + json.dumps(summary, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--labels", default="output/dev_labels/rug_dev_labels.jsonl")
    parser.add_argument("--out-dir", type=Path, default=Path("output/losing_token_review"))
    args = parser.parse_args(argv)
    reviews = [review_row(row) for row in losing_from_labels(load_labels(args.labels))]
    result = run(args.labels, args.out_dir)
    losing = [r for r in reviews if (r.get("return_pct") or 0.0) <= -0.90]
    print(json.dumps(result, indent=2, sort_keys=True))
    print(f"reviewed {len(losing)} losing tokens -> {args.out_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
