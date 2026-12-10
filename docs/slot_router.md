# Slot Router

`gateforge.slot_router` is a hot-pluggable, multi-port in-flight transaction tracker. It keeps a
table of slots, each moving through three explicit states, and exposes independent request,
response-injection and acknowledgement handshakes.

## Slot states

| Constant | Value | Meaning | Read back as |
| --- | --- | --- | --- |
| `S_IDLE` | 0 | unallocated | unallocated |
| `S_PENDING` | 1 | request accepted, no response yet | pending |
| `S_VALID` | 2 | response recorded, awaiting acknowledgement | valid |

Every observable slot stays in one of these states; there is no fourth "undefined success" state.

## Interfaces

Geometry is configured with `slot_count`, `port_count` (both powers of two) and `data_width`.

- Request side, per port: `PRESENT_i`, `REQ_VALID_i`, `REQ_DATA_i` inputs and `REQ_READY_i` output.
- Response injection, indexed by slot: `RESP_SLOT`, `RESP_VALID`, `RESP_DATA` inputs and
  `RESP_READY` output. A response is accepted only when the addressed slot is `S_PENDING`.
- Acknowledgement side, per port: `ACK_VALID_i`, `ACK_DATA_i`, `ACK_STATUS_i` outputs and
  `ACK_READY_i` input.
- `SLOT_STATUS_i` exposes the current state of each slot directly.

## Guarantees

- **Hot-plug ownership.** Clearing `PRESENT_i` only stops that port winning new, not-yet-accepted
  requests. A slot already published keeps the owner recorded at allocation, so its completion can
  never appear on another port's acknowledgement path.
- **Independent directions.** Request allocation, response injection and acknowledgement operate on
  independent handshake signals; stalling one port never blocks a legal operation on another port.
- **No spurious success.** Non-selected acknowledgement ports read `S_IDLE`, and a response aimed
  at a non-pending slot is rejected.
- **Bounded, latch-free storage.** State is a fixed slot table of registers. Yosys reports
  "No latch inferred", and storage grows linearly with the number of slots/ports.

## Verification

- `pytest test/test_slot_router.py`: GateForge-level checks (configuration, generated structure,
  present gating, owner-keyed acknowledgement, storage scaling).
- `python test/run_slot_router_formal.py`: bounded model checking. It generates the 4x4 DUT,
  compiles the assertion wrapper `test/slot_router_formal.sv` to SMT-LIBv2 with Yosys
  (`clk2fflogic`) and checks it with cvc5 via `yosys-smtbmc`.
- Verilator `--lint-only -Wall` passes with no warnings; Yosys `check -assert` passes.

The formal wrapper encodes nine property groups (legal states, reset state, single grant with
present gating, response-only-on-pending, valid transition on accepted response, single
acknowledgement with explicit idle status, idle-table silence, hot-plug ownership, legal state
transitions). A mutation that removes the present gating is rejected by the hot-plug property.
