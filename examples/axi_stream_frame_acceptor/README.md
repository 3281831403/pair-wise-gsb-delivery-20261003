# AXI Stream Frame Acceptor

`axi_stream_frame_acceptor` is a small AXI4-Stream word receiver for a
board-side sample storage port with only 8 or 16 words of physical buffering.
It keeps frame boundaries and ownership with each buffered word, applies
backpressure instead of dropping a blocked tail, and exposes independent,
clearable rejection reasons.

## Behavior

- The data FIFO has exactly `DEPTH` addressable words (`8` or `16` in the
  reference configurations). Occupancy and free space are count-based, so a
  frame whose length equals the physical depth is accepted on its final word.
- A push and a pop in the same cycle do not consume an extra slot. The count,
  pointer, `OCCUPANCY`, and `FREE_WORDS` outputs update from the same clocked
  state.
- With source and sink both ready, the datapath transfers one word per cycle.
  The first accepted word is visible at the FWFT output after one clock edge;
  the externally observed first-word latency is at most two cycles.
- Each memory entry stores `{FRAME_ID, TLAST, TDATA}`. While the downstream
  port is stalled, the old data, `TLAST`, and frame ID remain unchanged.
- Frame state is reset at every `TLAST` boundary. A rejected or malformed
  frame cannot leave its length or ID as the starting state for the next legal
  frame.
- `MAX_FRAME_WORDS` only widens the frame-length counter. It does not allocate
  a buffer sized for a complete long frame; physical storage remains
  `DEPTH * (DATA_WIDTH + FRAME_ID_WIDTH + 1)` bits.

## Status

`STATUS_CODE` is the code for the most recently completed frame:

| Code | Meaning | Sticky output |
|---:|---|---|
| `0` | Accepted within the configured bounds | none |
| `1` | Early termination / shorter than `MIN_FRAME_WORDS` or declared length | `EARLY_END` |
| `2` | Actual length exceeds `MAX_FRAME_WORDS` or declared length | `LENGTH_TOO_LONG` |
| `3` | No immediate space for a length-admitted frame | `NO_SPACE` |

The three sticky flags are independent. `STATUS_EVENT` pulses when a frame end
is processed; `STATUS_FRAME_ID` and `STATUS_LENGTH` record the failing frame.
Pulse `STATUS_CLEAR` to clear the sticky diagnostics and latest status code.

Set `FRAME_LENGTH_MODE=1` to sample the optional `S_FRAME_LENGTH` sideband on
the first beat and perform start-of-frame length/capacity admission. In the
default `FRAME_LENGTH_MODE=0`, the module uses ordinary AXI handshaking and
detects the minimum/maximum rules from the actual `TLAST`-delimited length.

## Files

- `axi_stream_frame_acceptor.v` - synthesizable RTL.
- `tb_axi_stream_frame_acceptor.v` - self-checking Icarus/Verilator testbench.
- `test_axi_stream_frame_acceptor.py` - parameterized pytest runner and Yosys
  synthesis/lint checks.

## Verification

Run the complete regression:

```sh
python -m pytest examples/axi_stream_frame_acceptor/test_axi_stream_frame_acceptor.py -q
```

The pytest covers depth 8 and 16 for:

- identical data at the end of one frame and the start of the next,
- exact-depth short-frame acceptance,
- a mid-frame downstream stall with stable word/ownership,
- back-to-back one-word-per-cycle throughput,
- early termination, excessive length, and insufficient space,
- recovery of the next legal frame after each error,
- Yosys synthesis with zero check problems and Verilator lint.

A direct simulation can also be run with Icarus Verilog:

```sh
iverilog -g2012 -s tb_axi_stream_frame_acceptor \
  -o /tmp/frame_acceptor.vvp \
  axi_stream_frame_acceptor.v tb_axi_stream_frame_acceptor.v
vvp /tmp/frame_acceptor.vvp
```

Select a test configuration through testbench parameters:

```sh
iverilog -g2012 \
  -Ptb_axi_stream_frame_acceptor.TEST_CASE=3 \
  -Ptb_axi_stream_frame_acceptor.DEPTH=16 \
  -Ptb_axi_stream_frame_acceptor.FRAME_LENGTH_MODE=1 \
  -s tb_axi_stream_frame_acceptor \
  -o frame_acceptor.vvp \
  axi_stream_frame_acceptor.v tb_axi_stream_frame_acceptor.v
vvp frame_acceptor.vvp
```

`TEST_CASE` values are `0` functional, `1` early end, `2` too long, and `3`
insufficient space.
