#-------------------------------------------------------------------------------
# ifunc_diag/ingest.py
#
# Turns the debugger's JSONL event stream for one process into a RunRecord and
# performs the central classification. The classification only relies on
# observed addresses plus the per-run AddressBook; it never imports an address
# from another run.
#
# Event stream (one JSON object per line), produced by the GDB collector:
#   {"event": "run_start",  "run_id": ..., "target": ..., "cpu_label": ...,
#    "argv": [...]}
#   {"event": "module_load", "soname": ..., "path": ..., "build_id": ...,
#    "load_bias": "0x..", "vaddr_base": "0x..", "start": "0x..", "end": "0x.."}
#   {"event": "module_unload", "soname": ...}
#   {"event": "symbol_break", "symbol": ..., "trampoline": "0x..",
#    "stop": "0x..", "got_slot": "0x..", "got_value": "0x.."}
#   {"event": "symbol_resolved", "symbol": ..., "post_call": "0x..",
#    "stop": "0x..", "resolver_return_target": "0x..",
#    "insn_bytes": "..", "return_value": 123}
#   {"event": "run_end", "exit_code": 0}
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import json
from typing import Any, Iterable, Optional

from .addressbook import AddressBook, AddressState
from .elfstatic import StaticELF
from .model import (
    AddrObservation,
    EvidenceKind,
    ModuleInfo,
    ResolveStatus,
    RunRecord,
    SymbolObservation,
    StaticSymbolEvidence,
)


def _as_int(value: Any) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    text = str(value).strip()
    if not text:
        return None
    return int(text, 0)


def load_trace(
    lines: Iterable[str],
    static_provider: Optional['StaticSymbolProvider'] = None,
) -> RunRecord:
    """Parse a JSONL event stream into a fully classified RunRecord."""
    builder = _RunBuilder(static_provider)
    for line_number, raw in enumerate(lines, start=1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            event = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f'malformed trace line {line_number}: {exc}') from exc
        builder.handle(event)
    return builder.finalize()


class StaticSymbolProvider:
    """Optional hook that supplies static evidence from ELF files.

    The trace can be analysed on its own (static fields then stay empty), but
    attaching a provider lets the record distinguish "declared STT_GNU_IFUNC"
    (static evidence) from "this implementation actually executed" (trace).
    """

    def evidence_for(self, path: str, soname: str, symbol: str) -> Optional[StaticSymbolEvidence]:
        raise NotImplementedError


class ELFSymbolProvider(StaticSymbolProvider):
    """Reads static evidence from disk on demand, opening one ELF at a time."""

    def __init__(self) -> None:
        self._cache: dict[str, Optional[StaticELF]] = {}

    def _open(self, path: str) -> Optional[StaticELF]:
        if path in self._cache:
            return self._cache[path]
        try:
            reader: Optional[StaticELF] = StaticELF(path)
        except Exception:  # unreadable/non-ELF path: degrade to trace-only mode
            reader = None
        self._cache[path] = reader
        return reader

    def evidence_for(self, path: str, soname: str, symbol: str) -> Optional[StaticSymbolEvidence]:
        reader = self._open(path)
        if reader is None:
            return None
        return reader.symbol_evidence(symbol, soname)

    def close(self) -> None:
        for reader in self._cache.values():
            if reader is not None:
                reader.close()
        self._cache.clear()


class _RunBuilder:
    def __init__(self, static_provider: Optional[StaticSymbolProvider]) -> None:
        self.static_provider = static_provider
        self.run_id = 'unknown'
        self.target_path = ''
        self.cpu_label = ''
        self.argv: list[str] = []
        self.modules: list[ModuleInfo] = []
        self._module_index: dict[str, ModuleInfo] = {}
        self.observations: dict[str, SymbolObservation] = {}
        self._target_path_by_soname: dict[str, str] = {}
        self._exit_code: Optional[int] = None
        self._last_debugger_stop: Optional[int] = None
        self._warnings: list[str] = []

    def handle(self, event: dict[str, Any]) -> None:
        kind = event.get('event')
        handler = {
            'run_start': self._on_run_start,
            'module_load': self._on_module_load,
            'module_unload': self._on_module_unload,
            'symbol_break': self._on_symbol_break,
            'symbol_resolved': self._on_symbol_resolved,
            'debugger_stop': self._on_debugger_stop,
            'collector_warning': self._on_warning,
            'run_end': self._on_run_end,
        }.get(kind)
        if handler is None:
            raise ValueError(f'unknown trace event: {kind!r}')
        handler(event)

    def _on_run_start(self, event: dict[str, Any]) -> None:
        self.run_id = str(event.get('run_id', 'run'))
        self.target_path = str(event.get('target', ''))
        self.cpu_label = str(event.get('cpu_label', ''))
        self.argv = list(event.get('argv', []))

    def _on_module_load(self, event: dict[str, Any]) -> None:
        soname = str(event['soname'])
        module = ModuleInfo(
            soname=soname,
            path=str(event.get('path', '')),
            build_id=event.get('build_id'),
            load_bias=_as_int(event.get('load_bias'))
            if event.get('load_bias') is not None else 0,
            vaddr_base=_as_int(event.get('vaddr_base'))
            if event.get('vaddr_base') is not None else 0,
            start_vaddr=_as_int(event.get('start'))
            if event.get('start') is not None else 0,
            end_vaddr=_as_int(event.get('end'))
            if event.get('end') is not None else 0,
            loaded=True,
            evidence=EvidenceKind.TRACE,
        )
        # Replace any earlier incarnation rather than merging spans, so an
        # unload followed by a reload cannot resurrect retired address data.
        self.modules = [item for item in self.modules if item.soname != soname]
        self.modules.append(module)
        self._module_index[soname] = module
        self._target_path_by_soname[soname] = module.path

    def _on_module_unload(self, event: dict[str, Any]) -> None:
        soname = str(event['soname'])
        index = next(
            (i for i, module in enumerate(self.modules) if module.soname == soname),
            None,
        )
        if index is None:
            return
        current = self.modules[index]
        self.modules[index] = ModuleInfo(
            soname=current.soname,
            path=current.path,
            build_id=current.build_id,
            load_bias=current.load_bias,
            vaddr_base=current.vaddr_base,
            start_vaddr=current.start_vaddr,
            end_vaddr=current.end_vaddr,
            loaded=False,
            evidence=current.evidence,
        )
        self._module_index.pop(soname, None)

    def _observation(self, symbol: str) -> SymbolObservation:
        observation = self.observations.get(symbol)
        if observation is None:
            observation = SymbolObservation(name=symbol, static=None)
            self.observations[symbol] = observation
        return observation

    @staticmethod
    def _mark_ifunc(observation: SymbolObservation, event: dict[str, Any]) -> None:
        if event.get('is_ifunc'):
            observation.is_ifunc_subject = True

    def _on_symbol_break(self, event: dict[str, Any]) -> None:
        symbol = str(event['symbol'])
        observation = self._observation(symbol)
        self._mark_ifunc(observation, event)
        observation.addresses = AddrObservation(
            trampoline_vaddr=_as_int(event.get('trampoline')),
            post_call_vaddr=observation.addresses.post_call_vaddr,
            stop_vaddr=_as_int(event.get('stop')),
        )
        got_slot = _as_int(event.get('got_slot'))
        got_value = _as_int(event.get('got_value'))
        book = AddressBook(self.modules)
        # The pre-call indirect slot still pointing at the trampoline/PLT
        # address where the debugger stopped is the signature of "not
        # resolved yet". A bound target would point elsewhere (the impl).
        if got_value is not None:
            target = book.resolve(got_value)
            trampoline = observation.addresses.trampoline_vaddr
            if target.state is AddressState.MAPPED and (
                got_value == trampoline or self._inside_plt(got_value)
            ):
                observation.status = ResolveStatus.NOT_RESOLVED
                observation.notes.append(
                    'GOT/PLT slot still targets lazy resolver at first breakpoint'
                )

    def _on_symbol_resolved(self, event: dict[str, Any]) -> None:
        symbol = str(event['symbol'])
        observation = self._observation(symbol)
        self._mark_ifunc(observation, event)
        post_call = _as_int(event.get('post_call'))
        stop = _as_int(event.get('stop'))
        observation.addresses = AddrObservation(
            trampoline_vaddr=observation.addresses.trampoline_vaddr,
            post_call_vaddr=post_call,
            stop_vaddr=stop if stop is not None else observation.addresses.stop_vaddr,
        )
        if 'return_value' in event:
            observation.return_value = _as_int(event.get('return_value'))
        if event.get('insn_bytes'):
            observation.target_insn_bytes = str(event['insn_bytes'])

        book = AddressBook(self.modules)
        target_address = post_call if post_call is not None else stop
        resolution = book.resolve(target_address)
        if resolution.is_usable and resolution.module is not None:
            module = resolution.module
            observation.status = ResolveStatus.RESOLVED
            observation.target_module_soname = module.soname
            observation.target_file_offset = resolution.file_offset
            observation.target_static_vaddr = resolution.static_vaddr
            observation.notes.append(
                'resolved target located in a live mapping via execution trace'
            )
        elif resolution.state is AddressState.UNLOADED:
            # Explicitly refuse to invent an image-relative location from a
            # numeric address whose module has already been unloaded.
            observation.status = ResolveStatus.INSUFFICIENT_TRACE
            observation.notes.append(
                'target module already unloaded; address not back-filled from '
                'any other mapping or run'
            )
        else:
            observation.status = ResolveStatus.INSUFFICIENT_TRACE
            observation.notes.append('resolved target address has no live mapping')

    def _on_run_end(self, event: dict[str, Any]) -> None:
        # Marker retained for future exit-code reporting; classification does
        # not depend on the process exit code.
        self._exit_code = _as_int(event.get('exit_code'))

    def _on_debugger_stop(self, event: dict[str, Any]) -> None:
        # The collector already records the real stop point on symbol events;
        # this generic stop is kept for completeness and does not alter status.
        self._last_debugger_stop = _as_int(event.get('stop'))

    def _on_warning(self, event: dict[str, Any]) -> None:
        self._warnings.append(str(event.get('message', '')))

    @staticmethod
    def _inside_plt(address: Optional[int]) -> bool:
        # The collector does not assume section headers in every mapping; the
        # authoritative not-resolved signal is equality with the trampoline.
        # This hook is kept for future PLT-range annotations and stays False
        # so we never downgrade a genuinely bound target to "not resolved".
        return False

    def finalize(self) -> RunRecord:
        book = AddressBook(self.modules)
        for symbol, observation in self.observations.items():
            if observation.status is ResolveStatus.INSUFFICIENT_TRACE and not observation.notes:
                if observation.addresses.trampoline_vaddr is None:
                    observation.notes.append(
                        'symbol never reached; no breakpoint sample collected'
                    )
                else:
                    observation.notes.append(
                        'breakpoint hit but no post-resolution sample captured'
                    )
            self._attach_static(symbol, observation)
            # Re-validate any claimed target against the final map so an unload
            # observed later downgrades a stale resolution honestly.
            self._revalidate_target(book, observation)

        record = RunRecord(
            run_id=self.run_id,
            target_path=self.target_path,
            cpu_label=self.cpu_label,
            argv=self.argv,
            modules=list(self.modules),
            symbols=dict(self.observations),
        )
        return record

    def _attach_static(self, symbol: str, observation: SymbolObservation) -> None:
        if self.static_provider is None or not self.target_path:
            return
        # Prefer the main executable's declaration; fall back to the module the
        # resolved target landed in (the IFUNC implementation often lives in a
        # shared libc rather than in the test program itself).
        candidate_paths = [
            (self.target_path, self._main_soname()),
        ]
        if observation.target_module_soname:
            module = self._module_index.get(observation.target_module_soname)
            if module is not None and module.path:
                candidate_paths.append((module.path, module.soname))
        for path, soname in candidate_paths:
            evidence = self.static_provider.evidence_for(path, soname, symbol)
            if evidence is not None:
                observation.static = evidence
                break

    def _main_soname(self) -> str:
        import os

        return os.path.basename(self.target_path)

    @staticmethod
    def _revalidate_target(book: AddressBook, observation: SymbolObservation) -> None:
        if observation.status is not ResolveStatus.RESOLVED:
            return
        address = observation.addresses.post_call_vaddr
        resolution = book.resolve(address)
        if resolution.state is AddressState.MAPPED:
            return
        observation.status = ResolveStatus.INSUFFICIENT_TRACE
        observation.target_module_soname = None
        observation.target_file_offset = None
        observation.target_static_vaddr = None
        observation.notes.append(
            'target mapping retired before record finalization'
        )


def classify_symbol(
    observation: SymbolObservation,
    book: AddressBook,
) -> ResolveStatus:
    """Pure re-classification helper, handy for tests and re-audits."""
    post_call = observation.addresses.post_call_vaddr
    if post_call is None:
        if observation.addresses.trampoline_vaddr is not None:
            return ResolveStatus.NOT_RESOLVED
        return ResolveStatus.INSUFFICIENT_TRACE
    resolution = book.resolve(post_call)
    if resolution.state is AddressState.MAPPED:
        return ResolveStatus.RESOLVED
    return ResolveStatus.INSUFFICIENT_TRACE


def build_run_record(
    lines: Iterable[str],
    static_provider: Optional[StaticSymbolProvider] = None,
) -> RunRecord:
    """Convenience wrapper kept stable as the public ingestion entry point."""
    return load_trace(lines, static_provider)


def load_run_record(path: str) -> RunRecord:
    """Load a previously persisted RunRecord JSON file.

    Batch auditing calls this per process and lets the record go out of scope
    afterwards, so no whole corpus of process images stays resident.
    """
    with open(path, 'r', encoding='utf-8') as handle:
        data = json.load(handle)
    return RunRecord.from_dict(data)
