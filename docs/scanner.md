# Three-state probe scanner

The synthesizable scanner is defined in `src/gateforge/scanner.py` as
`ThreeStateScannerModule` (with `ScannerModule` as an alias).

Generate Verilog with:

```powershell
python -m gateforge gateforge.scanner:ThreeStateScannerModule -o scanner.v
```

The repository also contains the currently generated `scanner.v`; the unit tests
verify that it matches the GateForge source.

## Scan contract

- Legal scan codes are one-hot `001`, `010`, and `100`, corresponding to probe groups
  `0`, `1`, and `2`.
- A legal code selects exactly one group. `probe_select` is forced to `000` for an
  illegal code, during recovery, and while `enable` is low.
- `debug_state` always exposes the raw state register for diagnostics.
- Without faults, the state advances `001 -> 010 -> 100 -> 001`.
- Invalid states are `_OneHot3` failures: any multi-bit state and `000`.

## Sample and response handshake

`sample_valid` presents one sample with `sample_group` and `sample_epoch`.
`sample_ready` accepts it. The zero-latency form of the handshake is:

1. `sample_valid` is asserted with the current group.
2. The external side asserts `sample_ready` and returns a matching
   `response_valid`/`response_epoch`/`response_group`.
3. The scanner emits `record_valid` with the completed group and epoch, advances the
   scan state, and can publish the next group on the same clock edge.

With continuous zero-latency responses this yields one sample per clock in strict
group order. If the response is delayed, the scanner waits in one fixed response state
instead of allocating a state or counter per group or per wait cycle.

## Fault and recovery contract

- A newly detected illegal state asserts `fault` for one cycle and sets `fault_active`.
- `fault_active` suppresses repeated notifications while the same illegal state is held.
  After recovery, a new illegal state is an independent anomaly and notifies again.
- On the fault edge no new sample is published. Any announced sample that was not
  accepted is completed with `record_valid`, its original `record_group`,
  its original `record_epoch`, and `record_status = 1` (aborted).
- An accepted sample still waiting for its response is also completed as aborted.
- The epoch advances on every fault and on any restart that cancels an active
  transaction. A late response with an old epoch raises `stale_response` and cannot
  produce a record in the new session.
- Recovery ignores `enable` and takes exactly two clock edges:
  1. Load the explicit entry state `001`; `recovered` pulses and `recovering` is high.
  2. Leave recovery. If `enable` is high on that edge, the first sample is published
     immediately with `sample_group = 0`.

The fault/recovery logic uses one 2-bit FSM register plus one recovery-phase bit. It
does not duplicate the three legal scan states or response-wait cycles into additional
state registers, and all storage is edge-triggered (no inferred latches).

## Testbench

`test/scanner_tb.v` injects:

- a double-bit illegal snapshot `011`,
- an all-zero illegal snapshot `000`,
- a legal snapshot `010` for a normal restart,
- a held illegal snapshot to prove the fault notification is not repeated,
- a stale pre-fault response to prove epoch isolation.

Run the focused tests with:

```powershell
python -m unittest test.test_scanner -v
```

The RTL test locates Icarus Verilog/Yosys from `PATH`, `OSS_CAD_SUITE`, or the
repository's native toolchain layout. The synthesis test runs Yosys through
`read_verilog`, `hierarchy`, `proc`, `opt`, and `check`.
