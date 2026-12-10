# Fixed width data mover

`datamover.py` implements a fixed-width streaming data mover with header
validation, frame bookkeeping and a bounded first-word-fall-through (FWFT)
elastic buffer.  It is written in MyHDL and converts to clean Verilog.

## Blocks

- `frame_checker` keeps independent registered state for a bad header and a
  missing payload beat (`i_gap`).  The verdict is published when a frame
  closes on an accepted end-of-frame beat.
- `stream_fifo` is a depth-bounded FWFT ring buffer.  Occupancy never exceeds
  `depth`; a simultaneous read frees a slot in the same clock, which is what
  keeps full throughput on a continuously ready output.  A clocked output view
  holds the current word stable across a read clock.
- `status_fifo` stores one independent completion code per frame.
- `DataMover` wires the blocks together and maintains accept, take and error
  counters from real handshake events.

## Guarantees covered by the tests

- Handshake only commits on simultaneous `valid`/`ready`; holding the same
  value without `valid` never creates a transfer.
- Header corruption and payload gaps are distinct, independent error sources
  and do not leak into the following frame.
- Equal-valued adjacent frames keep separate identity.
- In-flight level stays within `depth`, including under back pressure.
- Continuous ready sustains one accept and one take per clock; the first word
  is visible within two clocks and frame status settles within two clocks of
  the header.
- All storage is clocked and combinational outputs are fully assigned, so the
  converted design infers no latches.

Run the suite from the repository root with:

```
.venv/Scripts/python.exe -m pytest datamover/ -q
```
