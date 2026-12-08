#-------------------------------------------------------------------------------
# ifunc_diag/model.py
#
# Plain data containers shared by the static reader, the trace ingester, the
# address book and the report renderer. Keeping the data model free of any
# debugger or ELF I/O makes the decision logic trivially unit-testable.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import enum
from dataclasses import dataclass, field
from typing import Any, Optional


class EvidenceKind(enum.Enum):
    """Where a piece of information came from.

    STATIC  - read from an ELF file on disk, never from a running process.
    TRACE   - observed by the debugger during one specific process run.
    DERIVED - computed by this tool from static and/or trace facts.
    """

    STATIC = 'static'
    TRACE = 'trace'
    DERIVED = 'derived'


class ResolveStatus(enum.Enum):
    """The answer to "which implementation actually ran?".

    NOT_RESOLVED       - the symbol's GOT/PLT slot still pointed at the lazy
                         resolver trampoline when it was observed; no target
                         implementation had been selected yet.
    RESOLVED           - the debugger observed the indirect slot being bound
                         and the target implementation that was entered.
    INSUFFICIENT_TRACE - the program never reached the symbol (or the relevant
                         breakpoint did not hit) so the data cannot answer the
                         question. This is a sampling limitation, not a fact
                         about the binary.
    """

    NOT_RESOLVED = 'not_resolved'
    RESOLVED = 'resolved'
    INSUFFICIENT_TRACE = 'insufficient_trace'


@dataclass(frozen=True)
class ModuleInfo:
    """A shared object or executable as mapped during *one* run.

    ``load_bias`` is the difference between the runtime base address and the
    ELF p_vaddr base. ``file_offset`` for a runtime virtual address is then
    ``runtime_vaddr - (load_bias + first_pt_load_vaddr)`` and points at a stable
    position inside the image regardless of ASLR.
    """

    soname: str
    path: str
    build_id: Optional[str]
    load_bias: int
    vaddr_base: int
    start_vaddr: int
    end_vaddr: int
    loaded: bool
    evidence: EvidenceKind

    def contains(self, address: int) -> bool:
        return self.loaded and self.start_vaddr <= address < self.end_vaddr

    def to_dict(self) -> dict[str, Any]:
        return {
            'soname': self.soname,
            'path': self.path,
            'build_id': self.build_id,
            'load_bias': _hex(self.load_bias),
            'vaddr_base': _hex(self.vaddr_base),
            'start_vaddr': _hex(self.start_vaddr),
            'end_vaddr': _hex(self.end_vaddr),
            'loaded': self.loaded,
            'evidence': self.evidence.value,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'ModuleInfo':
        return cls(
            soname=data['soname'],
            path=data['path'],
            build_id=data.get('build_id'),
            load_bias=_int(data['load_bias']),
            vaddr_base=_int(data['vaddr_base']),
            start_vaddr=_int(data['start_vaddr']),
            end_vaddr=_int(data['end_vaddr']),
            loaded=bool(data['loaded']),
            evidence=EvidenceKind(data['evidence']),
        )


@dataclass(frozen=True)
class AddrObservation:
    """One runtime address with the three meanings kept separate.

    The prompt explicitly requires that these stay distinct:

    * ``trampoline_vaddr`` - the address executed *before* the first call
                             (typically a PLT stub / lazy resolver entry),
    * ``post_call_vaddr``  - the address held by the indirect slot or reached
                             by the indirect jump *after* resolution,
    * ``stop_vaddr``       - the address where the debugger actually stopped
                             (its PC at the breakpoint / observation point).

    Collapsing any two of these would make a PLT address look like the chosen
    implementation, which is the exact ambiguity this tool exists to remove.
    Each field also carries ``None`` when that stage was not observed, so an
    absent stage is reported as insufficient sampling rather than guessed.
    """

    trampoline_vaddr: Optional[int] = None
    post_call_vaddr: Optional[int] = None
    stop_vaddr: Optional[int] = None

    def to_dict(self) -> dict[str, Any]:
        return {
            'trampoline_vaddr': _hex_opt(self.trampoline_vaddr),
            'post_call_vaddr': _hex_opt(self.post_call_vaddr),
            'stop_vaddr': _hex_opt(self.stop_vaddr),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'AddrObservation':
        return cls(
            trampoline_vaddr=_int_opt(data.get('trampoline_vaddr')),
            post_call_vaddr=_int_opt(data.get('post_call_vaddr')),
            stop_vaddr=_int_opt(data.get('stop_vaddr')),
        )


@dataclass(frozen=True)
class StaticSymbolEvidence:
    """Everything the static symbol report can tell us about a symbol.

    This deliberately cannot answer "which implementation ran": it only records
    the declaration. ``is_ifunc`` is the GNU indirect-function marker
    (STT_GNU_IFUNC) and ``resolver_vaddr`` is the resolver declared in the same
    object when one is visible in the static symbol table.
    """

    name: str
    soname: str
    is_ifunc: bool
    is_import: bool
    symbol_type: str
    bind: str
    static_vaddr: Optional[int]
    resolver_vaddr: Optional[int]
    got_plt_vaddr: Optional[int]
    relocation_type: Optional[str]
    defined_here: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'soname': self.soname,
            'is_ifunc': self.is_ifunc,
            'is_import': self.is_import,
            'symbol_type': self.symbol_type,
            'bind': self.bind,
            'static_vaddr': _hex_opt(self.static_vaddr),
            'resolver_vaddr': _hex_opt(self.resolver_vaddr),
            'got_plt_vaddr': _hex_opt(self.got_plt_vaddr),
            'relocation_type': self.relocation_type,
            'defined_here': self.defined_here,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'StaticSymbolEvidence':
        return cls(
            name=data['name'],
            soname=data['soname'],
            is_ifunc=bool(data['is_ifunc']),
            is_import=bool(data['is_import']),
            symbol_type=data['symbol_type'],
            bind=data['bind'],
            static_vaddr=_int_opt(data.get('static_vaddr')),
            resolver_vaddr=_int_opt(data.get('resolver_vaddr')),
            got_plt_vaddr=_int_opt(data.get('got_plt_vaddr')),
            relocation_type=data.get('relocation_type'),
            defined_here=bool(data['defined_here']),
        )


@dataclass
class SymbolObservation:
    """Static declaration plus the per-run trace for one symbol.

    The ordinary imported control symbol is represented with exactly the same
    structure, so every run carries both an IFUNC subject and a plain import
    side by side.
    """

    name: str
    static: Optional[StaticSymbolEvidence]
    is_ifunc_subject: bool = False
    addresses: AddrObservation = field(default_factory=AddrObservation)
    status: ResolveStatus = ResolveStatus.INSUFFICIENT_TRACE
    target_module_soname: Optional[str] = None
    target_file_offset: Optional[int] = None
    target_static_vaddr: Optional[int] = None
    target_symbol_name: Optional[str] = None
    target_insn_bytes: Optional[str] = None
    return_value: Optional[int] = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            'name': self.name,
            'static': self.static.to_dict() if self.static else None,
            'is_ifunc_subject': self.is_ifunc_subject,
            'addresses': self.addresses.to_dict(),
            'status': self.status.value,
            'target_module_soname': self.target_module_soname,
            'target_file_offset': _hex_opt(self.target_file_offset),
            'target_static_vaddr': _hex_opt(self.target_static_vaddr),
            'target_symbol_name': self.target_symbol_name,
            'target_insn_bytes': self.target_insn_bytes,
            'return_value': None if self.return_value is None else str(self.return_value),
            'notes': list(self.notes),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SymbolObservation':
        static = data.get('static')
        return cls(
            name=data['name'],
            static=StaticSymbolEvidence.from_dict(static) if static else None,
            is_ifunc_subject=bool(data.get('is_ifunc_subject', False)),
            addresses=AddrObservation.from_dict(data.get('addresses', {})),
            status=ResolveStatus(data['status']),
            target_module_soname=data.get('target_module_soname'),
            target_file_offset=_int_opt(data.get('target_file_offset')),
            target_static_vaddr=_int_opt(data.get('target_static_vaddr')),
            target_symbol_name=data.get('target_symbol_name'),
            target_insn_bytes=data.get('target_insn_bytes'),
            return_value=(
                int(data['return_value']) if data.get('return_value') is not None else None
            ),
            notes=list(data.get('notes', [])),
        )


@dataclass
class RunRecord:
    """Everything captured for a single process execution.

    A record is fully self contained: it holds the module map, the symbols of
    interest and the run label. Records are loaded and discarded one process at
    a time, so batch auditing never keeps a whole set of process images in
    memory. A record never contains data from another run.
    """

    run_id: str
    target_path: str
    cpu_label: str
    argv: list[str] = field(default_factory=list)
    modules: list[ModuleInfo] = field(default_factory=list)
    symbols: dict[str, SymbolObservation] = field(default_factory=dict)
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema_version': self.schema_version,
            'run_id': self.run_id,
            'target_path': self.target_path,
            'cpu_label': self.cpu_label,
            'argv': list(self.argv),
            'modules': [module.to_dict() for module in self.modules],
            'symbols': {name: obs.to_dict() for name, obs in self.symbols.items()},
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'RunRecord':
        record = cls(
            run_id=data['run_id'],
            target_path=data['target_path'],
            cpu_label=data.get('cpu_label', ''),
            argv=list(data.get('argv', [])),
            modules=[ModuleInfo.from_dict(item) for item in data.get('modules', [])],
        )
        record.schema_version = int(data.get('schema_version', 1))
        for name, item in data.get('symbols', {}).items():
            record.symbols[name] = SymbolObservation.from_dict(item)
        return record


def _hex(value: int) -> str:
    return hex(value)


def _hex_opt(value: Optional[int]) -> Optional[str]:
    return None if value is None else hex(value)


def _int(value: str | int) -> int:
    return int(value, 0) if isinstance(value, str) else int(value)


def _int_opt(value: Optional[str | int]) -> Optional[int]:
    if value is None:
        return None
    return _int(value)
