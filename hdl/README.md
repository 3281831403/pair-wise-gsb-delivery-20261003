# Dual-Channel Histogram

The GateForge source of truth is `src/gateforge/dual_histogram.py`.  It is
parameterized by bin count and counter width; the checked configurations are
8 bins x 8 bits and 16 bins x 8 bits.

Generate the checked Verilog artifacts with:

```sh
python -m gateforge.dual_histogram --bins 8 \
  --module-name DualChannelHistogram \
  -o hdl/dual_channel_histogram_8.v
python -m gateforge.dual_histogram --bins 16 \
  --module-name DualChannelHistogram16 \
  -o hdl/dual_channel_histogram_16.v
```

## Protocol

- `clk` is the clock and `rst` is a synchronous active-high reset.
- `source0_valid/source0_class` and `source1_valid/source1_class` accept one
  classifier result per source per cycle.
- Two valid results in the same cycle to the same class add two to that bin;
  results to different classes update separate bins.
- `read_request/read_address` performs a read-and-clear.  The registered
  `read_data` returns the complete pending batch, while `read_valid` marks a
  valid response.  A valid zero is therefore distinct from the reset/no-response
  state where `read_valid` is low.
- When new samples arrive in the same cycle as a read of the same bin, the
  returned value contains the old batch and the cleared bin starts with only the
  same-cycle arrivals.
- Each bin saturates independently at `2 ** count_width - 1`.

## Verification

Run the focused regression:

```sh
python -m pytest test/test_dual_histogram.py -q
```

The regression covers clean GateForge compilation, Yosys synthesis and resource
scaling, a Z3/Yosys SMT reference-equivalence check, and an Icarus directed plus
5000-cycle randomized testbench (`test/dual_histogram_tb.v`).

For the current 8-bit configurations, Yosys `-noabc` statistics give:

| Configuration | Cells | Flip-flops | Wire bits | Ratio vs. 8 bins |
| --- | ---: | ---: | ---: | ---: |
| 8 bins | 676 | 73 | 1035 | 1.000 |
| 16 bins | 1355 | 137 | 2076 | 2.004 cells / 1.877 FFs / 2.006 wires |

All key resource ratios are below the required 2.5x limit, and Yosys `check`
reports no problems.
