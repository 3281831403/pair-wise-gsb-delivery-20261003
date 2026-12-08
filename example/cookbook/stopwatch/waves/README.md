# Captured waveforms

Both VCDs were produced by `capture_waveforms.py` with a 128-cycle frame,
4-cycle blank interval and a 28-cycle active window per digit.

Signals useful for review:

* `clock` — scan clock;
* `value`, `write`, `ready`, `accept` — control port and request handshake;
* `frame` — pulse at the boundary where `active_data` changes;
* `active_data` — one complete BCD sample used for the frame;
* `digit_sel` — one-hot digit select (always zero during `blank`);
* `blank` — exactly four scan cycles between digits;
* `seg` — segment output (`7'h7f` while blank).

`tens_ones_carry.vcd` queues `0099` and `0100` while one frame is in progress.
The two following frames therefore show `0099` then `0100`; the tens and ones
digits both change from 9 to 0 at the same frame boundary.

`ones_only.vcd` queues `0123` and `0124` under the same conditions.  Only the
ones digit changes in the second frame.
