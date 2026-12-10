"""Command-line entry point and convenience import for the scanner design."""

import sys

from gateforge.compiler import CompileModule
from gateforge.scanner import ScannerModule, ThreeStateScanner, ThreeStateScannerModule


__all__ = ["ScannerModule", "ThreeStateScanner", "ThreeStateScannerModule"]


if __name__ == "__main__":
    CompileModule(ThreeStateScannerModule, sys.stdout)
