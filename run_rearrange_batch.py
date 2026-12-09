#!/usr/bin/env python3
"""Canonical entry point: run the 200-sample rearrangement verification batch.

Examples
--------
python run_rearrange_batch.py
python run_rearrange_batch.py --lean-check
python run_rearrange_batch.py --inject-fail G0007
"""

import sys

from rearrange_lab.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["batch", *sys.argv[1:]]))
