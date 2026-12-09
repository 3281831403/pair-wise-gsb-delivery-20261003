#!/usr/bin/env python3
"""New-session consumer: independently check arbitrary target values.

Examples
--------
python run_rearrange_consumer.py --targets 2,5,7,99
python run_rearrange_consumer.py --group G0002 --target 99
"""

import sys

from rearrange_lab.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["consume", *sys.argv[1:]]))
