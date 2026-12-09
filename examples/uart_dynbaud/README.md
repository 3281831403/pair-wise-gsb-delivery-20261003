# UART with fractional baud rate and double-buffered reconfiguration

This example extends the basic `examples/uart` design for a transmitter
clock that is **not** an integer multiple of the target bit rate, and for
rate changes that arrive while a frame is already being sent.

## Modules

- `UartTx` (`uart_dynbaud.py`): 8N1 transmitter. `div` is the average
  number of input clocks per bit and does not need to be an integer ratio.
  A phase accumulator closes each bit after either `floor(div)` or
  `ceil(div)` clocks (Bresenham-style scheduling), so every bit edge stays
  within one input clock of its ideal position with no accumulated drift,
  however long the link runs.
- `UartRx` (`uart_dynbaud.py`): matching receiver. It uses the identical
  phase rule, offset by half a bit from the detected start edge, so its
  sampling window stays centered on the transmitter bit even for fractional
  rates and across rate changes. The integer-ratio `dout`/`valid`
  handshake from the original interface is unchanged.
- `ConfigBank` (`uart_dynbaud.py`): double-buffered rate configuration. It
  keeps at most the active divisor and one pending request. A request is
  committed only at a frame boundary (`frame_end`), so a frame already in
  flight keeps its rate while later frames observe the new configuration.

## Configuration status

`status` identifies which request is currently effective:

- `0` idle, no pending request;
- `1` one request is queued, waiting for a frame boundary;
- `2` a request has just been committed (one-cycle pulse);
- `3` a request arrived while the queue was full and was dropped
  (one-cycle pulse), so an unapplied request is always distinguishable.

Reset clears the pending entry, restores the default divisor, and leaves
the line idle at logic one.

## Guarantees

- A complete frame is driven with one fixed rate; the rate can only change
  between frames.
- Back-to-back words have no extra idle gap and no missing, narrow, or
  repeated bits.
- At most one pending configuration is retained; arbitration when a frame
  end, a new word, and a new configuration coincide is deterministic.
- Only a handful of small counters and a shift register are used, keeping
  timing and area comparable to the original fixed-rate UART.

## Tests

- `test_uart_dynbaud.py`: loopback of mixed integer/fractional-rate frames
  with rate changes, queue overflow, and line-integrity checks.
- `test_config_bank.py`: directed status/ownership sequence including
  same-cycle request and frame-boundary collisions.
- `test_phase_accuracy.py`: TX edge positions compared against a Python
  reference of the fractional scheduler (error bounded by one clock).
- `test_longrun.py`: 42 back-to-back frames rotating through fractional
  rates, checking every received word and the absence of glitches.
- `test_reset.py`: reset while a request is pending, verifying the
  unapplied configuration is discarded and the idle line stays high.

Run with `make test` (requires Icarus Verilog on `PATH`).
