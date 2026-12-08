#-------------------------------------------------------------------------------
# ifunc_diag: local, re-runnable diagnostics for GNU indirect (IFUNC) symbols
#
# This package is intentionally self contained and only depends on the
# in-tree copy of pyelftools. It separates three kinds of evidence so that a
# report can always say *why* a conclusion was reached:
#
#   * static evidence  - facts read from ELF files only (symbol table,
#                        GNU_IFUNC type, relocations, build-id, ...),
#   * trace evidence   - facts observed by the debugger while the process ran
#                        (actual break/stop addresses, resolved targets, ...),
#   * inference        - conclusions derived by combining the two, always
#                        labelled as such rather than presented as raw fact.
#
# Every record is scoped to a single process execution (a "run"). Addresses are
# never shared between runs: a numeric address that made sense in one address
# space is not reused to fill gaps in another one. See ifunc_diag.addressbook.
#-------------------------------------------------------------------------------
from .model import (
    EvidenceKind,
    ResolveStatus,
    ModuleInfo,
    AddrObservation,
    SymbolObservation,
    StaticSymbolEvidence,
    RunRecord,
)
from .addressbook import AddressBook, AddressResolution
from .ingest import (
    load_trace,
    classify_symbol,
    build_run_record,
    load_run_record,
)
from .compare import compare_runs, SymbolComparison
from .report import render_run_report, render_comparison_report

__all__ = [
    'EvidenceKind',
    'ResolveStatus',
    'ModuleInfo',
    'AddrObservation',
    'SymbolObservation',
    'StaticSymbolEvidence',
    'RunRecord',
    'AddressBook',
    'AddressResolution',
    'load_trace',
    'classify_symbol',
    'build_run_record',
    'load_run_record',
    'compare_runs',
    'SymbolComparison',
    'render_run_report',
    'render_comparison_report',
]

__version__ = '0.1.0'
