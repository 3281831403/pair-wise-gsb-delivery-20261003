"""
Controlled-sample collector driven by a *running* GDB.

The collector is the only component that talks to a live process, and it does
so strictly read-only.  At a real stop point it:

1. enumerates the threads GDB knows about and snapshots their registers,
2. resolves each module's TLS variable address via GDB's own TLS machinery
   (``&module'var``), which fails before first access - that failure is the
   authoritative "instance absent" signal, and
3. reads the variable bytes with the inferior-memory reader, never evaluating
   an expression that could call inferior code or mutate its state.

The GDB-dependent surface is isolated behind :class:`GdbBackend`; the JSONL
writer :class:`TlsSampleWriter` only needs a small backend protocol, so it can
be unit-tested with :class:`FakeGdbBackend` on any platform.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Protocol, Sequence


class CollectorError(Exception):
    """Raised when a sample cannot be collected consistently."""


class GdbBackend(Protocol):
    """Minimal read-only surface the writer needs from the debugger."""

    def inferiors(self) -> List[Any]: ...

    def selected_thread_id(self) -> int: ...

    def select_thread(self, thread_id: int) -> None: ...

    def thread_ids(self) -> List[int]: ...

    def register(self, thread_id: int, name: str) -> int: ...

    def register_snapshot(self, thread_id: int) -> Dict[str, int]: ...

    def symbol_address(self, expression: str) -> int:
        """Return &expression; raise if the symbol/instance is unavailable."""

    def read_memory(self, address: int, size: int) -> bytes: ...

    def module_path(self, module_id: str) -> Optional[str]: ...

    def endian(self) -> str: ...


@dataclass
class ModuleSpec:
    """A module to sample: its sample id and the on-disk ELF for metadata."""

    module_id: str
    path: str
    variables: Sequence[str]


#: Registers captured for every thread at a stop.  fs_base is the x86_64 TLS
#: base; the general-purpose set makes the record a genuine register snapshot
#: rather than a single value.
DEFAULT_REGISTERS = (
    'fs_base',
    'rsp',
    'rip',
    'rbp',
)


@dataclass
class TlsSampleWriter:
    """Writes JSONL sample records through a pluggable, read-only backend."""

    run_id: str
    backend: GdbBackend
    stream: Any
    architecture: str = 'x86_64'
    endian: str = 'little'
    _counter: int = field(default=0, init=False)

    def _next_id(self, prefix: str) -> str:
        self._counter += 1
        return f'{prefix}-{self._counter:06d}'

    def _emit(self, record: Dict[str, Any]) -> None:
        self.stream.write(json.dumps(record, sort_keys=True) + '\n')

    def write_run(self) -> None:
        self._emit(
            {
                'type': 'run',
                'run_id': self.run_id,
                'architecture': self.architecture,
                'endian': self.endian,
            }
        )

    def write_image(self, spec: ModuleSpec, load_address: int = 0) -> None:
        self._emit(
            {
                'type': 'image',
                'id': self._next_id('img'),
                'run_id': self.run_id,
                'module_id': spec.module_id,
                'path': os.path.abspath(spec.path),
                'load_address': load_address,
            }
        )

    def write_stop(self, stop_id: str, reason: str) -> None:
        self._emit(
            {
                'type': 'stop',
                'id': self._next_id('stop'),
                'run_id': self.run_id,
                'stop_id': stop_id,
                'reason': reason,
            }
        )

    def sample_stop(
        self,
        stop_id: str,
        modules: Sequence[ModuleSpec],
        variable_sizes: Optional[Dict[str, int]] = None,
    ) -> None:
        """Record every (thread, module, variable) cell at the current stop.

        Missing threads/modules simply do not appear in the output, which is
        how an incomplete external snapshot is represented; the analyzer keeps
        everything that *was* delivered.
        """
        sizes = variable_sizes or {}
        thread_ids = list(self.backend.thread_ids())

        for tid in thread_ids:
            registers = self.backend.register_snapshot(tid)
            self._emit(
                {
                    'type': 'thread',
                    'id': self._next_id('thr'),
                    'run_id': self.run_id,
                    'stop_id': stop_id,
                    'thread_id': tid,
                    'registers': registers,
                }
            )

        for spec in modules:
            for tid in thread_ids:
                self._sample_thread_module(stop_id, spec, tid, sizes)

    def _sample_thread_module(
        self,
        stop_id: str,
        spec: ModuleSpec,
        tid: int,
        sizes: Dict[str, int],
    ) -> None:
        observations: List[tuple[str, Optional[int]]] = []
        for variable in spec.variables:
            expression = f"{spec.module_id}'{variable}"
            try:
                address = self.backend.symbol_address(expression)
            except Exception:
                # GDB cannot resolve the per-thread TLS address before the
                # thread has instantiated the block.
                observations.append((variable, None))
                continue
            observations.append((variable, address))

        absent = all(address is None for _, address in observations)
        self._emit(
            {
                'type': 'tls_observation',
                'id': self._next_id('obs'),
                'run_id': self.run_id,
                'stop_id': stop_id,
                'thread_id': tid,
                'module_id': spec.module_id,
                'state': 'absent' if absent else 'present',
            }
        )
        if absent:
            return

        for variable, address in observations:
            if address is None:
                # Block exists (another variable resolved) but this cell was
                # not delivered: leave it to the analyzer as UNKNOWN.
                continue
            size = sizes.get(variable, 4)
            raw = self.backend.read_memory(address, size)
            self._emit(
                {
                    'type': 'tls_memory',
                    'id': self._next_id('mem'),
                    'run_id': self.run_id,
                    'stop_id': stop_id,
                    'thread_id': tid,
                    'module_id': spec.module_id,
                    'variable': variable,
                    'address': address,
                    'size': size,
                    'value_hex': raw.hex(),
                    'endian': self.backend.endian(),
                }
            )


class FakeGdbBackend:
    """Deterministic in-memory backend for unit tests; performs no I/O."""

    def __init__(
        self,
        threads: Sequence[int],
        addresses: Dict[tuple, Optional[int]],
        memory: Dict[int, bytes],
        registers: Optional[Dict[tuple, int]] = None,
        endian: str = 'little',
        paths: Optional[Dict[str, str]] = None,
    ):
        self._threads = list(threads)
        self._addresses = addresses
        self._memory = memory
        self._registers = registers or {}
        self._endian = endian
        self._paths = paths or {}
        self.selected: Optional[int] = None
        self.memory_reads: List[tuple] = []

    def inferiors(self):
        return [object()]

    def selected_thread_id(self) -> int:
        return self._threads[0]

    def select_thread(self, thread_id: int) -> None:
        self.selected = thread_id

    def thread_ids(self) -> List[int]:
        return list(self._threads)

    def register(self, thread_id: int, name: str) -> int:
        return self._registers.get((thread_id, name), 0)

    def register_snapshot(self, thread_id: int) -> Dict[str, int]:
        return {
            name: self.register(thread_id, name)
            for name in DEFAULT_REGISTERS
        }

    def symbol_address(self, expression: str) -> int:
        if expression not in self._addresses:
            raise CollectorError(f'cannot resolve {expression}')
        address = self._addresses[expression]
        if address is None:
            raise CollectorError(f'no TLS instance for {expression}')
        return address

    def read_memory(self, address: int, size: int) -> bytes:
        self.memory_reads.append((address, size))
        return self._memory[address][:size]

    def module_path(self, module_id: str) -> Optional[str]:
        return self._paths.get(module_id)

    def endian(self) -> str:
        return self._endian


# ---------------------------------------------------------------------------
# Real GDB integration (only imported/used inside an actual GDB process).
# ---------------------------------------------------------------------------
try:  # pragma: no cover - exercised only inside GDB
    import gdb as _gdb  # type: ignore
except ImportError:  # pragma: no cover
    _gdb = None


class GdbNativeBackend:  # pragma: no cover - requires a live GDB session
    """Adapter over the real ``gdb`` Python module; all calls are read-only."""

    def inferiors(self):
        return _gdb.inferiors()

    def selected_thread_id(self) -> int:
        return _gdb.selected_thread().num

    def select_thread(self, thread_id: int) -> None:
        _gdb.execute(f'thread {thread_id}', to_string=True)

    def thread_ids(self) -> List[int]:
        return [thread.num for thread in _gdb.selected_inferior().threads()]

    def register(self, thread_id: int, name: str) -> int:
        self.select_thread(thread_id)
        frame = _gdb.selected_frame()
        return int(frame.read_register(name))

    def register_snapshot(self, thread_id: int) -> Dict[str, int]:
        self.select_thread(thread_id)
        frame = _gdb.selected_frame()
        return {
            name: int(frame.read_register(name)) for name in DEFAULT_REGISTERS
        }

    def symbol_address(self, expression: str) -> int:
        # parse_and_eval of an address expression does not execute inferior
        # code; it only asks GDB's symbol/TLS machinery where the cell lives.
        value = _gdb.parse_and_eval(f'&({expression})')
        return int(value)

    def read_memory(self, address: int, size: int) -> bytes:
        return bytes(_gdb.selected_inferior().read_memory(address, size))

    def module_path(self, module_id: str) -> Optional[str]:
        for progspace in _gdb.current_progspace().objfiles():
            if progspace.filename and module_id in progspace.filename:
                return progspace.filename
        return None

    def endian(self) -> str:
        architecture = _gdb.selected_inferior().architecture()
        # GDB architecture names carry an explicit endian suffix; default to
        # little endian for the common unsuffixed x86_64/i386 names.
        name = architecture.name()
        is_big = ':big' in name or name.startswith('aarch64_be')
        return 'big' if is_big else 'little'


if _gdb is not None:  # pragma: no cover - only exists inside GDB

    class TlsSampleCommand(_gdb.Command):
        """Collect TLS samples at the current stop.

        Usage: tls-sample OUTFILE RUN_ID STOP_ID MODULE:VAR[,VAR...] ...
        """

        def __init__(self) -> None:
            super().__init__('tls-sample', _gdb.COMMAND_DATA)

        def invoke(self, argument: str, from_tty: bool) -> None:
            args = _gdb.string_to_argv(argument)
            if len(args) < 4:
                raise _gdb.GdbError(
                    'usage: tls-sample OUTFILE RUN_ID STOP_ID '
                    'MODULE:VAR[,VAR...] ...'
                )
            outfile, run_id, stop_id = args[:3]
            specs = [self._parse_spec(token) for token in args[3:]]
            backend = GdbNativeBackend()
            with open(outfile, 'a', encoding='utf-8') as stream:
                writer = TlsSampleWriter(
                    run_id=run_id,
                    backend=backend,
                    stream=stream,
                    architecture=_gdb.selected_inferior().architecture().name(),
                    endian=backend.endian(),
                )
                if stream.tell() == 0:
                    writer.write_run()
                    for spec in specs:
                        path = backend.module_path(spec.module_id)
                        if path is not None:
                            spec = ModuleSpec(spec.module_id, path, spec.variables)
                        writer.write_image(spec)
                writer.write_stop(stop_id, _gdb.execute('frame', to_string=True))
                writer.sample_stop(stop_id, specs)

        @staticmethod
        def _parse_spec(token: str) -> ModuleSpec:
            module_id, _, var_list = token.partition(':')
            return ModuleSpec(
                module_id=module_id,
                path=module_id,
                variables=tuple(var_list.split(',')),
            )

    TlsSampleCommand()
