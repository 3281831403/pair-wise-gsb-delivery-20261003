# Quality-Licensed Sampling Channel

A synthesizable, bounded two-slot sampling channel for the described
quality-license/cancel/reacquisition behavior.

## Files

- `rtl/quality_sample_channel.v`: parameterized Verilog-2012 RTL.
- `sim/tb_quality_sample_channel.v`: self-checking directed Icarus testbench.
- `formal/quality_sample_channel_formal.sv`: interface reference model for
  SymbiYosys/SMTBMC.
- `formal/quality_sample_channel.sby`: SBY/Z3 proof configuration.
- `../tests/quality_sample_channel/test_quality_sample_channel.py`: pytest
  wrapper that compiles and runs the Verilog testbench.

## Protocol

The default configuration has two fixed slots (`SLOT_COUNT=2`).

1. A new sample uses `sample_valid/sample_ready/sample_data`.
2. On the accepted handshake, the channel allocates a slot and emits a
   channel-owned unique token on the next cycle via `accept_valid/accept_id`.
3. Quality completion uses `grant_valid/grant_id/grant_ok`. A grant is matched
   only to a slot currently in `STATE_WAIT` with the same token.
4. Withdrawal uses `cancel_valid/cancel_id`. Cancellation is accepted only
   for a still-pending token and atomically frees its slot.
5. Approved samples are enqueued in publication order. The result head is
   presented on `result_valid/result_data/result_id` and remains stable until
   `result_ready` is asserted.
6. One-cycle observations are provided for publication, retrieval completion,
   cancellation, and quality rejection: `published_*`, `completed_*`,
   `canceled_*`, and `rejected_*`.

The token, not the payload value or slot position, is the ownership key. A
canceled acquisition cannot be completed by a delayed grant carrying its old
token. A later identical payload is a new acquisition with a new token, and an
old permission cannot complete that new record.

When cancel and grant name the same pending token in the same cycle,
cancellation has priority. The grant is suppressed and no result is published.

## Timing and Capacity

- Consecutive accepted samples can be accepted at one per cycle while slots are
  available.
- `sample_ready` is low when all slots are occupied, providing valid
  backpressure.
- A grant sampled at a clock edge updates the slot/queue state; the approved
  result is readable after that edge, i.e. within the required two-cycle bound.
- A published head is held until read. Later approvals queue behind it and do
  not replace the unread head.
- Storage is a fixed two-slot register array plus a two-entry circular result
  queue. Cancellation, rejection, completion, and repeated resampling reclaim
  entries; no event-driven allocation grows with time.

## Verification

Run the pytest wrapper:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/quality_sample_channel/test_quality_sample_channel.py -q
```

Run Icarus directly:

```powershell
iverilog -g2012 -Wall -o quality_sample_channel/build/tb_qsc.vvp `
  quality_sample_channel/sim/tb_quality_sample_channel.v `
  quality_sample_channel/rtl/quality_sample_channel.v
vvp -M - quality_sample_channel/build/tb_qsc.vvp
```

The bundled relocated OSS CAD Suite in this environment may require
`-B <oss-cad-suite>/lib/ivl` for `iverilog`; the pytest wrapper detects that
directory automatically. `-M -` avoids the relocated default VPI module path
in `vvp`.

Run the bounded k-induction proof:

```powershell
Set-Location quality_sample_channel/formal
sby -f quality_sample_channel.sby
```

The directed testbench covers consecutive throughput and full backpressure,
approval latency, same-cycle cancel/grant collision, early cancellation with a
late old grant, identical-payload reacquisition, ordered stable publication
under a later queue entry, rejection cleanup, and 32 repeated cancel/resample
loops.

Yosys `proc`/`check` reports no inferred latches and zero check problems for
the RTL.
