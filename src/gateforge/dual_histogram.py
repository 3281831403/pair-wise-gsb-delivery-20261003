from __future__ import annotations

"""Parameterized two-source histogram with collision-safe read-and-clear.

Each source can accept one classifier result per cycle.  Two valid results with
the same class add two to the same bin; results with different classes update
separate bins.  A read request returns the complete pending count of the
selected bin and clears that batch.  If new results arrive in the same cycle as
a read, the returned value belongs to the old batch while the cleared bin starts
with exactly the same-cycle arrivals.  Counts saturate independently at
``2 ** count_width - 1``.  ``read_valid`` is a response-valid bit and remains
distinct from ``read_data == 0``.
"""

import argparse
import sys
from typing import Any

from gateforge.compiler import CompileModuleToString
from gateforge.dsl import _else, _if, always, const, reg, wire


DEFAULT_NUM_BINS = 8
DEFAULT_COUNT_WIDTH = 8


def address_width(num_bins: int) -> int:
    if num_bins < 1:
        raise ValueError("num_bins must be positive")
    return max(1, (num_bins - 1).bit_length())


def DualChannelHistogram(
        num_bins: int = DEFAULT_NUM_BINS,
        count_width: int = DEFAULT_COUNT_WIDTH) -> None:
    addr_width = address_width(num_bins)
    count_max = (1 << count_width) - 1

    clk = wire("clk").input.port
    rst = wire("rst").input.port

    source0_valid = wire("source0_valid").input.port
    source0_class = wire("source0_class", addr_width).input.port
    source1_valid = wire("source1_valid").input.port
    source1_class = wire("source1_class", addr_width).input.port

    read_request = wire("read_request").input.port
    read_address = wire("read_address", addr_width).input.port
    read_data = reg("read_data", count_width).output.port
    read_valid = reg("read_valid").output.port

    counts = reg("count", count_width).array(num_bins)

    def saturated_next(base: Any, arrivals: Any) -> Any:
        available_room = const(count_max, count_width) - base
        overflow = arrivals > available_room
        return overflow.cond(
            const(count_max, count_width),
            base + arrivals)

    normal_next: list[Any] = []
    read_clear_next: list[Any] = []

    for bin_index in range(num_bins):
        bin_constant = const(bin_index, addr_width)
        match0 = source0_valid & (source0_class == bin_constant)
        match1 = source1_valid & (source1_class == bin_constant)
        hit0 = match0.cond(
            const(1, count_width), const(0, count_width))
        hit1 = match1.cond(
            const(1, count_width), const(0, count_width))
        arrivals = hit0 + hit1

        normal_next.append(saturated_next(counts[bin_index], arrivals))
        read_clear_next.append(hit0 + hit1)

    with always(clk.posedge):
        with _if(rst):
            read_valid <<= 0
            read_data <<= 0
            for bin_index in range(num_bins):
                counts[bin_index] <<= 0
        with _else():
            read_valid <<= read_request
            with _if(read_request):
                read_data <<= counts[read_address]

            for bin_index in range(num_bins):
                selected_by_read = read_request & (
                    read_address == const(bin_index, addr_width))
                with _if(selected_by_read):
                    counts[bin_index] <<= read_clear_next[bin_index]
                with _else():
                    counts[bin_index] <<= normal_next[bin_index]


def DualChannelHistogram8() -> None:
    DualChannelHistogram(DEFAULT_NUM_BINS, DEFAULT_COUNT_WIDTH)


def DualChannelHistogram16() -> None:
    DualChannelHistogram(16, DEFAULT_COUNT_WIDTH)


def render_dual_histogram(
        num_bins: int = DEFAULT_NUM_BINS,
        count_width: int = DEFAULT_COUNT_WIDTH,
        module_name: str | None = None) -> str:
    if module_name is None:
        module_name = f"DualChannelHistogram_{num_bins}B_{count_width}b"
    return CompileModuleToString(
        DualChannelHistogram,
        moduleName=module_name,
        moduleKwargs={
            "num_bins": num_bins,
            "count_width": count_width,
        })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the dual-channel histogram Verilog.")
    parser.add_argument("--bins", type=int, default=DEFAULT_NUM_BINS)
    parser.add_argument("--count-width", type=int, default=DEFAULT_COUNT_WIDTH)
    parser.add_argument("--module-name", default=None)
    parser.add_argument("--output", "-o", default=None)
    args = parser.parse_args(argv)

    verilog = render_dual_histogram(
        args.bins, args.count_width, args.module_name)
    if args.output is None:
        sys.stdout.write(verilog)
    else:
        with open(args.output, "w", encoding="utf-8", newline="\n") as output:
            output.write(verilog)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
