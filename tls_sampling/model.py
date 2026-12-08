"""
Data model for the TLS sampling toolkit.

The central distinction made everywhere in this package is between:

* a thread that has *not* yet instantiated a module's TLS block
  (:data:`InstanceState.ABSENT`), and
* a thread whose TLS block exists and happens to hold a zero value
  (:data:`InstanceState.PRESENT` with ``value == 0``).

A third state, :data:`InstanceState.UNKNOWN`, covers incomplete external
  snapshots: records that were not delivered for a (thread, module) pair.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class InstanceState(str, Enum):
    """Lifecycle state of one thread's TLS block for one module."""

    #: The debugger reported that no TLS block exists yet for this
    #: (thread, module) pair (first access has not happened).
    ABSENT = 'absent'

    #: A TLS block exists; its bytes were captured in the sample.
    PRESENT = 'present'

    #: The external snapshot did not contain a record for this pair, so
    #: nothing can be concluded without changing the observed program.
    UNKNOWN = 'unknown'


@dataclass(frozen=True)
class VariableRef:
    """Identifies a TLS variable inside a particular loaded module.

    Variable names are only unique within a single module; two shared
    libraries may define a TLS variable with the same name, so the module id
    (matching an ``image`` record in the sample log) always qualifies it.
    """

    module_id: str
    variable: str

    def as_tuple(self) -> tuple[str, str]:
        return self.module_id, self.variable


@dataclass(frozen=True)
class TlsSymbolInfo:
    """An ``STT_TLS`` symbol as described by the ELF template."""

    name: str
    #: Byte offset of the variable inside the module's TLS block.
    offset: int
    size: int
    #: Initial bytes as found in the PT_TLS file image (zero-padded for
    #: .tbss / MemSiz > FileSiz).  This is a template value, not a runtime one.
    initial_bytes: bytes

    @property
    def initial_value(self) -> Optional[int]:
        """Initial value as an unsigned integer, if a clean width was found."""
        if self.size in (1, 2, 4, 8):
            return int.from_bytes(self.initial_bytes, 'little', signed=False)
        return None


@dataclass(frozen=True)
class ThreadVariableValue:
    """One reported cell: a variable as observed by one thread at one stop."""

    module_id: str
    variable: str
    thread_id: int
    state: InstanceState
    #: Decoded runtime value; ``None`` unless state is PRESENT.
    value: Optional[int]
    #: Raw runtime bytes; empty unless state is PRESENT.
    raw: bytes
    #: Id of the sample record the runtime value was traced to.  ``None`` for
    #: ABSENT / UNKNOWN cells, which have no memory record by definition.
    sample_id: Optional[str]
    #: Stop point (checkpoint) this observation belongs to.
    stop_id: str
    #: Initial value from the ELF template, for cross-checking.
    initial_value: Optional[int]
    #: Thread's fs_base register from the register snapshot, when available.
    fs_base: Optional[int] = None

    def to_dict(self) -> dict:
        """JSON-friendly representation used by the CLI and by reports."""
        return {
            'module_id': self.module_id,
            'variable': self.variable,
            'thread_id': self.thread_id,
            'state': self.state.value,
            'value': self.value,
            'raw_hex': self.raw.hex(),
            'sample_id': self.sample_id,
            'stop_id': self.stop_id,
            'initial_value': self.initial_value,
            'fs_base': self.fs_base,
        }
