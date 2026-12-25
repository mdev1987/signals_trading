#!/usr/bin/env python3
"""Entry point for the isolated historical replay/delay optimizer research.

Example::

    .venv/bin/python src/historical_optimizer.py \\
        --days 2026-11-22 --hours 0 --workers 1 \\
        --run-name smoke_2026-11-22_h00
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from historical_research.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
