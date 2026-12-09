#!/usr/bin/env python3
"""Diagnose a value-set-only request (default: the 2/5 duplicate witness)."""

import sys

from rearrange_lab.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["set-only", *sys.argv[1:]]))
