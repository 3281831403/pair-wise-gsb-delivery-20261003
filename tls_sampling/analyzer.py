"""
Join ELF TLS templates with controlled runtime samples.

The analyzer never invents runtime values and never touches the observed
process: every runtime number comes from a ``tls_memory`` record in the sample
log and carries that record's id back into the report.  The ELF file is used
only for the template (initial value, offset, size, endianness) and is
optional - a sample log produced on another machine is fully usable on its
own.

Scans are streaming and filtered up front: only requested variables/threads
accumulate in memory, so the size of the sample files does not bound the
working set of a query.
"""
from __future__ import annotations

import os
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .elf_template import TlsTemplate
from .model import InstanceState, ThreadVariableValue, VariableRef
from .samples import SampleLog


class TlsAnalyzer:
    """Builds per-thread TLS reports from a sample log."""

    def __init__(self, sample_log: SampleLog):
        self._log = sample_log
        self._template_cache: Dict[str, Optional[TlsTemplate]] = {}

    def close(self) -> None:
        """Release every cached ELF template file handle."""
        for template in self._template_cache.values():
            if template is not None:
                template.close()
        self._template_cache.clear()

    def __enter__(self) -> 'TlsAnalyzer':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def query(
        self,
        variables: Optional[Sequence[VariableRef]] = None,
        thread_ids: Optional[Sequence[int]] = None,
        run_id: Optional[str] = None,
        stop_id: Optional[str] = None,
    ) -> List[ThreadVariableValue]:
        """Return one :class:`ThreadVariableValue` per requested instance.

        ``variables`` / ``thread_ids`` are the request filters.  ``None`` means
        "everything the sample records", but records outside the request are
        still discarded while streaming.  ``stop_id`` defaults to the last stop
        recorded for the run; real stop points therefore come exclusively from
        the live debugger records, never from the ELF template.
        """
        run_id = self._resolve_run_id(run_id)
        if stop_id is None:
            stop_id = self._log.latest_stop_id(run_id)
        if stop_id is None:
            return []

        wanted_vars = self._wanted_variables(variables)
        wanted_threads = set(thread_ids) if thread_ids is not None else None

        images: Dict[str, str] = {}
        live_threads: set[int] = set()
        fs_bases: Dict[int, int] = {}
        # (tid, module_id) -> observation state at this stop.
        observations: Dict[Tuple[int, str], str] = {}
        # (tid, module_id, variable) -> memory record payload.
        memories: Dict[Tuple[int, str, str], dict] = {}

        types = ('image', 'thread', 'tls_observation', 'tls_memory')
        for record in self._log.iter_records(types=types, run_id=run_id):
            kind = record.type
            if kind == 'image':
                images[record.get('module_id')] = self._resolve_path(
                    record.get('path'), record.source
                )
            elif kind == 'thread':
                if record.get('stop_id') != stop_id:
                    continue
                tid = record.get('thread_id')
                if isinstance(tid, int) and (
                    wanted_threads is None or tid in wanted_threads
                ):
                    live_threads.add(tid)
                    registers = record.get('registers') or {}
                    if isinstance(registers, dict) and isinstance(
                        registers.get('fs_base'), int
                    ):
                        fs_bases[tid] = registers['fs_base']
            elif kind == 'tls_observation':
                if record.get('stop_id') != stop_id:
                    continue
                tid = record.get('thread_id')
                module_id = record.get('module_id')
                if wanted_threads is not None and tid not in wanted_threads:
                    continue
                # Absence is a module-level fact shared by every variable in
                # the module, so it must not be filtered at variable granularity.
                observations[(tid, module_id)] = record.get('state')
            elif kind == 'tls_memory':
                if record.get('stop_id') != stop_id:
                    continue
                tid = record.get('thread_id')
                module_id = record.get('module_id')
                variable = record.get('variable')
                if wanted_threads is not None and tid not in wanted_threads:
                    continue
                key = (module_id, variable)
                if wanted_vars is not None and key not in wanted_vars:
                    continue
                memories[(tid, module_id, variable)] = record.data

        return self._build_report(
            wanted_vars=wanted_vars,
            wanted_threads=wanted_threads,
            live_threads=live_threads,
            observations=observations,
            memories=memories,
            images=images,
            stop_id=stop_id,
            fs_bases=fs_bases,
        )

    def query_grouped_by_thread(
        self,
        variables: Optional[Sequence[VariableRef]] = None,
        thread_ids: Optional[Sequence[int]] = None,
        run_id: Optional[str] = None,
        stop_id: Optional[str] = None,
    ) -> Dict[int, List[ThreadVariableValue]]:
        """Same as :meth:`query`, but grouped by thread id."""
        grouped: Dict[int, List[ThreadVariableValue]] = {}
        for cell in self.query(
            variables=variables,
            thread_ids=thread_ids,
            run_id=run_id,
            stop_id=stop_id,
        ):
            grouped.setdefault(cell.thread_id, []).append(cell)
        for cells in grouped.values():
            cells.sort(key=lambda cell: (cell.module_id, cell.variable))
        return dict(sorted(grouped.items()))

    # -- internals ---------------------------------------------------------

    def _resolve_run_id(self, run_id: Optional[str]) -> Optional[str]:
        if run_id is not None:
            return run_id
        available = self._log.run_ids()
        if len(available) > 1:
            raise ValueError(
                'sample log contains multiple runs '
                f'{available}; pass run_id explicitly'
            )
        return available[0] if available else None

    def _wanted_variables(
        self, variables: Optional[Sequence[VariableRef]]
    ) -> Optional[set[Tuple[str, str]]]:
        if variables is None:
            return None
        return {ref.as_tuple() for ref in variables}

    def _build_report(
        self,
        wanted_vars: Optional[set[Tuple[str, str]]],
        wanted_threads: Optional[set[int]],
        live_threads: set[int],
        observations: Dict[Tuple[int, str], str],
        memories: Dict[Tuple[int, str, str], dict],
        images: Dict[str, str],
        stop_id: str,
        fs_bases: Dict[int, int],
    ) -> List[ThreadVariableValue]:
        # Derive the instance universe from what was actually recorded, while
        # still honoring explicit requests.
        # Variable universe per module = explicit request union variables
        # actually seen in memory union variables declared by the ELF image.
        module_vars: Dict[str, set[str]] = {}
        for _tid, module_id, variable in memories:
            module_vars.setdefault(module_id, set()).add(variable)
        requested_modules = (
            {module_id for module_id, _ in wanted_vars}
            if wanted_vars is not None
            else set(images)
        )
        observed_modules = {module_id for _tid, module_id in observations}
        for module_id in requested_modules | observed_modules:
            for name in self._template_names(images.get(module_id)):
                module_vars.setdefault(module_id, set()).add(name)
        if wanted_vars is not None:
            for module_id, variable in wanted_vars:
                module_vars.setdefault(module_id, set()).add(variable)
        # Modules with only an absence observation and no image/template still
        # need a slot so an explicitly requested variable is reported ABSENT
        # rather than silently dropped.
        for module_id in observed_modules:
            module_vars.setdefault(module_id, set())

        thread_universe = set(live_threads)
        thread_universe.update(tid for tid, _ in observations)
        thread_universe.update(tid for tid, _, _ in memories)
        if wanted_threads is not None:
            thread_universe.update(wanted_threads)

        report: List[ThreadVariableValue] = []
        for tid in sorted(thread_universe):
            for module_id in sorted(module_vars):
                names = sorted(module_vars[module_id])
                for variable in names:
                    if wanted_vars is not None and (
                        module_id,
                        variable,
                    ) not in wanted_vars:
                        continue
                    report.append(
                        self._build_cell(
                            tid=tid,
                            module_id=module_id,
                            variable=variable,
                            observation=observations.get((tid, module_id)),
                            memory=memories.get((tid, module_id, variable)),
                            image_path=images.get(module_id),
                            stop_id=stop_id,
                            fs_base=fs_bases.get(tid),
                        )
                    )
        return report

    def _build_cell(
        self,
        tid: int,
        module_id: str,
        variable: str,
        observation: Optional[str],
        memory: Optional[dict],
        image_path: Optional[str],
        stop_id: str,
        fs_base: Optional[int],
    ) -> ThreadVariableValue:
        initial_value = self._initial_value(image_path, variable)

        if observation == InstanceState.ABSENT.value:
            # No TLS block yet: explicitly distinct from a present zero.
            return ThreadVariableValue(
                module_id=module_id,
                variable=variable,
                thread_id=tid,
                state=InstanceState.ABSENT,
                value=None,
                raw=b'',
                sample_id=None,
                stop_id=stop_id,
                initial_value=initial_value,
                fs_base=fs_base,
            )

        if memory is not None:
            raw = bytes.fromhex(memory.get('value_hex', ''))
            little_endian = self._little_endian(image_path, memory)
            value = (
                int.from_bytes(raw, 'little' if little_endian else 'big')
                if raw
                else 0
            )
            return ThreadVariableValue(
                module_id=module_id,
                variable=variable,
                thread_id=tid,
                state=InstanceState.PRESENT,
                value=value,
                raw=raw,
                sample_id=memory.get('id'),
                stop_id=stop_id,
                initial_value=initial_value,
                fs_base=fs_base,
            )

        # Block reported present without a memory record, or no observation at
        # all: the external snapshot is incomplete for this pair.  Other,
        # already-read cells remain untouched.
        return ThreadVariableValue(
            module_id=module_id,
            variable=variable,
            thread_id=tid,
            state=InstanceState.UNKNOWN,
            value=None,
            raw=b'',
            sample_id=None,
            stop_id=stop_id,
            initial_value=initial_value,
            fs_base=fs_base,
        )

    def _get_template(
        self, image_path: Optional[str]
    ) -> Optional[TlsTemplate]:
        if not image_path:
            return None
        if image_path not in self._template_cache:
            try:
                self._template_cache[image_path] = TlsTemplate(image_path)
            except Exception:  # unreadable/non-ELF: sample-only mode
                self._template_cache[image_path] = None
        return self._template_cache[image_path]

    @staticmethod
    def _resolve_path(path: Optional[str], source: str) -> Optional[str]:
        """Resolve sample-relative image paths; absolute paths pass through."""
        if not path:
            return path
        if os.path.isabs(path) and os.path.exists(path):
            return path
        base_dir = os.path.dirname(os.path.abspath(source))
        candidates = [
            path,
            os.path.join(base_dir, path),
            os.path.join(base_dir, '..', '..', path),
        ]
        for candidate in candidates:
            if os.path.exists(candidate):
                return os.path.abspath(candidate)
        return path

    def _initial_value(
        self, image_path: Optional[str], variable: str
    ) -> Optional[int]:
        template = self._get_template(image_path)
        if template is None:
            return None
        symbol = template.get_symbol(variable)
        return symbol.initial_value if symbol is not None else None

    def _template_names(self, image_path: Optional[str]) -> Iterable[str]:
        template = self._get_template(image_path)
        return template.variable_names() if template is not None else ()

    def _little_endian(self, image_path: Optional[str], memory: dict) -> bool:
        declared = memory.get('endian')
        if declared == 'big':
            return False
        if declared == 'little':
            return True
        template = self._get_template(image_path)
        if template is not None:
            return template.little_endian
        return True
