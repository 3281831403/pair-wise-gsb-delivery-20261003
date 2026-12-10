# EscapeEnc - Two-Stage Byte-Stuffing Escape Encoder

PyXHDL implementation of a frame escape encoder: reserved byte values must
never appear on the wire as-is, so they are expanded into a two-byte escape
sequence, while plain bytes flow through one byte per cycle with no bubbles.

## Protocol

* `ESC = 0x7D` and `FLAG = 0x7E` are reserved wire bytes.
* An input byte equal to `ESC` or `FLAG` is emitted as two wire bytes:
  `ESC` followed by `byte XOR 0x20`.
* The escape marker `ESC` itself is a legal input value (it is escaped like
  any other reserved byte), so the original frame content can always be
  recovered by inverting the protocol on the received byte stream
  (`wire_decode()` in `escape_enc.py` does exactly this and is checked
  against every generated frame at testbench build time).
* A frame ends (`M_LAST`) only on the *last wire byte belonging to the
  frame*. When the last input byte is escaped, end-of-frame is declared
  only when the second escape byte is actually taken
  (`M_VALID && M_READY && M_LAST`) - never on the escape marker.

## Design (`EscapeEnc`)

* Plain bytes pass through combinationally (`S_READY = M_READY`,
  `M_VALID = S_VALID`): one byte per cycle, no bubbles.
* An escaped byte is consumed together with the emission of the marker;
  the second byte (`saved ^ 0x20`) and its `M_LAST` are held in registers,
  so the downstream may stall for an arbitrary number of cycles after the
  first byte of a pair was accepted, without data corruption.
* Consecutive escape segments are throttled to exactly the number of wire
  cycles they need (`S_READY = 0` during the second beat). There is no
  frame buffer: total state is 10 flip-flops (1 state bit, 8 saved data
  bits, 1 saved last bit).
* The next frame may follow immediately; its first byte is never mixed
  with the previous frame's end event, because `M_LAST` only accompanies
  the wire byte it belongs to.

## Verification (`EscapeEncTb`)

The self-checking testbench drives a directed + randomized stimulus
(seeded) and compares, on every cycle, against a Python golden model:

* the serialized wire bytes (`M_DATA`) and end-of-frame positions
  (`M_LAST`), also while the downstream stalls mid-pair;
* the actual acceptance history: `S_READY` and `M_VALID` on every cycle
  (no bubbles on plain streams, exact throttling on escape segments);
* cleanup: at the end of the test every frame started on the wire must
  have been terminated exactly once (`mends == nframes`), and no byte may
  be left undelivered (`midx == nwire`, `sidx == nin`).

Directed cases include a reserved byte exactly at frame end, the escape
marker value as frame payload, single-byte escaped frames, consecutive
escape segments, back-to-back frames, and multi-cycle downstream stalls
right after the first byte of an escape pair.

## Running

```Shell
python examples/escape_enc/run_test.py [--seed N] [--rand_frames N]
```

This will:

1. Generate `EscapeEnc.sv` (DUT) and `EscapeEncTb.sv` (DUT + testbench)
   with PyXHDL.
2. Simulate the testbench with Icarus Verilog and fail on any `ERR:` line.
3. Lint the DUT with Verilator (`-Wall`, no `LATCH`).
4. Synthesize the DUT with Yosys: `check -assert`, assert no latch cells,
   and report the flip-flop count.

The OSS CAD Suite location defaults to the environment toolchain and can
be overridden with `OSS_CAD_SUITE`.

### Toolchain notes

* The PyXHDL support-library header (SystemVerilog packages using `let`)
  is stripped for Icarus/Yosys, which do not support it; the design itself
  is untouched. Verilator lints the full unstripped file.
* Named block labels (`seq : begin`) are stripped for Yosys only.
* The bundled `libvvp-1.dll` is patched at setup time: its VPI module path
  resolution relies on `GetShortPathNameA()`, which fails in sandboxed
  environments where path components cannot be opened; the patched copy
  derives the module path directly from `GetModuleFileNameA()`. The patch
  sites are verified byte-by-byte before being applied.
