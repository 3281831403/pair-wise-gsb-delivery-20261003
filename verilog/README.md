# RelockBitSlip waveform check

`tb_realign_bitslip.v` exercises the generated 8-bit `RelockBitSlip` with
three adjacent relock requests, including a request back to position zero,
followed by a constant `0xA5` stream with another position-zero relock.
The checked-in `waveform_summary.txt` is the cycle table extracted from the
Yosys-generated VCD and checked against the same pipeline model used by the
Migen unit tests.

Run the full export, simulation, VCD comparison, and Yosys statistics with:

```sh
python tools/verify_realign_bitslip.py --cycles 32 --stats
```

The waveform is written to:

```text
build/realign_bitslip/realign_boundary.vcd
```

In the displayed scenario, requests sampled at waveform cycles 9, 10, and 11
commit at cycles 11, 12, and 13; the later constant-bitmap request commits at
cycle 27.  The corresponding boundaries are:

| Commit cycle | Active position | First output |
|---:|---:|---:|
| 11 | 3 | `0x0a` |
| 12 | 6 | `0xc1` |
| 13 | 0 | `0x70` |
| 27 | 0 | `0xa5` |

Each boundary has `first=1`, `position` equal to the committed request, and
`first_data` equal to `o`.  The position-zero boundary is the request beat
`0x70`; the later `0xA5` boundary has the same data value as neighboring
cycles, so the `first`/`position`/`first_data` tags identify the lock boundary.
Repeated pre-switch bitmaps do not merge or hide the generation tag.

The RTL has only the fixed alignment history (`2*dw` bits), output and
first-word registers (`2*dw` bits total), and three position registers of
`ceil(log2(dw))` bits plus fixed pipeline/status bits.  The request pipeline
depth is two stages, so an arbitrary burst of requests does not allocate a
queue or one history per shift position.

For `dw=8`, the Yosys `proc; opt; stat -width` check in the verification
script reports 45 optimized register bits, below the explicit fixed bound
`4*8 + 3*3 + 5 = 46` bits.
