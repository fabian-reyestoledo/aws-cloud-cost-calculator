"""aws_cloud_cost_calculator package.

The command-line tools are plain scripts at the repository root:

    python cost_calculator.py          # estimate costs (or --list-instances)
    python fetch_vantage_data.py       # download/refresh the pricing cache

This module lets the installed `aws-cloud-cost-calculator` console script
delegate to the root-level cost_calculator.py entry point.
"""
from __future__ import annotations

import runpy
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def main() -> None:
    runpy.run_path(str(_ROOT / "cost_calculator.py"), run_name="__main__")
