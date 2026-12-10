# Firmware write diagnostics

`elftools.elf.write_audit` provides a local, measurement-only record of
firmware writes to a ordinary counter address.  It separates three pieces of
evidence that a final memory dump and a static symbol table cannot provide:

- the verifiable identity of the measurement run;
- each actual write attempt, including retries and their ordering;
- the terminal device result: acknowledged, allowed failure, or unconfirmed.

The ELF symbol and section layout are used only as the original address and
storage-layout report.  The auditor never rewrites the ELF or changes the
reported address.

## Command line

Resolve the existing `counter` symbol in the RISC-V relocation fixture:

```sh
python -m elftools.elf.write_audit layout \
  test/testfiles_for_readelf/riscv-relocs.o.elf --symbol counter
```

Run the built-in same-value success/failure/retry scenario and write compact
journals plus JSON reports:

```sh
python -m elftools.elf.write_audit demo --output build/firmware-audit
```

Decode a journal later:

```sh
python -m elftools.elf.write_audit replay \
  build/firmware-audit/reference-allowed-failure.fwdiag
```

Read saved JSON reports side by side:

```sh
python -m elftools.elf.write_audit compare build/firmware-audit
```

The root-level `firmware_write_audit.py` is a thin convenience entry point for
the same CLI and public API.

## Python API

```python
from elftools.elf.write_audit import (
    DiagnosticRecorder,
    MemoryDevice,
    compare_run_reports,
    execute_write,
    resolve_address_layout,
    sequence_failure_policy,
)

layout = resolve_address_layout(
    "test/testfiles_for_readelf/riscv-relocs.o.elf", "counter"
)

success = DiagnosticRecorder("run-confirmed", layout)
success_device = MemoryDevice(layout.address, 42, layout.size or 4)
execute_write(success, "round-1", success_device, value=42, width=4)

failed = DiagnosticRecorder("run-allowed-failure", layout)
failed_device = MemoryDevice(
    layout.address,
    42,
    layout.size or 4,
    failure_policy=sequence_failure_policy(["E_DEVICE_BUSY"]),
)
execute_write(failed, "round-1", failed_device, value=42, width=4)

comparison = compare_run_reports([success.report(), failed.report()])
print(comparison.render_table())
```

Both devices start with the same value `42` at `0x40`, so both final memory
readings are equal.  The reports nevertheless show one confirmed write and
one allowed failure that did not update storage.

## Evidence and limits

- Each report includes `identity.run_id`, `identity.run_uuid`, timestamp,
  optional firmware digest, and a fingerprint.
- Attempt and confirmation records are paired by `attempt_id`.  A missing
  confirmation is reported as `unconfirmed`; unchanged memory alone is never
  treated as proof that no attempt occurred.
- Counts are cumulative per run and round.  Failed retries remain in the
  counts after a later retry succeeds.
- Multiple rounds and runs are available independently in
  `RunReport.rounds` and in `compare_run_reports`.
- The default journal budget is `DEFAULT_MAX_JOURNAL_BYTES = 1 MiB`.
  The compact binary journal uses length-prefixed UTF-8 strings and fixed
  numeric fields; the JSON reports are human-readable derived views.
- `CompactWriteAudit` is the lower-overhead recorder for tight replay loops.
  Its unit test compares paired instrumented and uninstrumented loops with
  realistic firmware work and requires the median ratio to remain below 2x.
