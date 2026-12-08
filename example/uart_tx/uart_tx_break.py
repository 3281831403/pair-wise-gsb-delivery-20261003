"""Compatibility entry point for the break-capable UART transmitter.

The implementation, directed testbench and waveform comparison live in
``example/uart_break``. This module keeps the feature discoverable beside
the original ``example/uart_tx/uart_tx.py`` sender.
"""

import sys
from pathlib import Path

break_directory = Path(__file__).resolve().parents[1] / "uart_break"
if str(break_directory) not in sys.path:
    sys.path.insert(0, str(break_directory))

from uart_break_tx import UartBreakState, uart_break_tx  # noqa: E402

__all__ = ["UartBreakState", "uart_break_tx"]
