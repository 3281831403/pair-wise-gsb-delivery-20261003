"""Repository-root convenience entry point for firmware write auditing.

The canonical implementation lives in
:mod:`elftools.elf.write_audit` so it can reuse pyelftools' ELF symbol and
section layout parsing.  This module keeps a short, task-oriented import path
and command-line entry point.
"""

from __future__ import annotations

from elftools.elf.write_audit import (
    DEFAULT_MAX_JOURNAL_BYTES,
    AddressLayout,
    ComparisonReport,
    ComparisonRow,
    CompactWriteAudit,
    CountSummary,
    DeviceWriteError,
    DiagnosticRecorder,
    FirmwareWriteAuditor,
    MemoryDevice,
    MemoryReading,
    RunIdentity,
    RunReport,
    WriteAuditError,
    WriteExecutionResult,
    WriteEventRecord,
    analyze_write_runs,
    build_reference_scenario,
    compare_run_reports,
    decode_journal,
    execute_write,
    load_reports_from_directory,
    main,
    report_from_journal,
    resolve_address_layout,
    resolve_symbol_address,
    save_run_bundle,
    sequence_failure_policy,
)

__all__ = [
    "DEFAULT_MAX_JOURNAL_BYTES",
    "AddressLayout",
    "ComparisonReport",
    "ComparisonRow",
    "CompactWriteAudit",
    "CountSummary",
    "DeviceWriteError",
    "DiagnosticRecorder",
    "FirmwareWriteAuditor",
    "MemoryDevice",
    "MemoryReading",
    "RunIdentity",
    "RunReport",
    "WriteAuditError",
    "WriteExecutionResult",
    "WriteEventRecord",
    "analyze_write_runs",
    "build_reference_scenario",
    "compare_run_reports",
    "decode_journal",
    "execute_write",
    "load_reports_from_directory",
    "main",
    "report_from_journal",
    "resolve_address_layout",
    "resolve_symbol_address",
    "save_run_bundle",
    "sequence_failure_policy",
]


if __name__ == "__main__":
    raise SystemExit(main())
