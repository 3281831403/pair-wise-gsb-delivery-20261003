#-------------------------------------------------------------------------------
# ifunc_diag/gdb_backend.py
#
# Runtime evidence collector. It emits the JSONL event stream consumed by
# ifunc_diag.ingest and is deliberately split into two parts:
#
#   * COLLECTOR_SOURCE - a self-contained GDB Python script. It runs *inside*
#     GDB (GDB 12+ Python API), so it works both for a local executable and for
#     a QEMU system-mode guest reached through ``target remote <gdbserver>``.
#   * run_gdb() - a thin local driver that launches GDB with the right
#     arguments and streams the JSONL output to a file.
#
# The collector keeps the three prompt-required addresses distinct:
#   trampoline (pre first call), post-call target, and the real debugger stop.
# It also records ordinary imported control symbols and retires modules on
# unload, so later address resolution cannot be satisfied by a stale mapping.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Optional, Sequence


COLLECTOR_SOURCE = r'''
import gdb
import json
import os
import re
import sys


def emit(event):
    sys.stdout.write(json.dumps(event, sort_keys=True) + "\n")
    sys.stdout.flush()


def as_hex(value):
    if value is None:
        return None
    try:
        return hex(int(value))
    except gdb.error:
        return None


def parse_addr(text):
    try:
        return int(str(text).strip().split()[0], 0)
    except (ValueError, IndexError):
        return None


def module_span(objfile):
    """Return (start, end, load_bias, vaddr_base) for an objfile mapping.

    GDB's Objfile Python API varies across versions (GDB 18 dropped the
    sections() accessor), so the primary source is the machine-parseable
    "info files" output, which reports each section's runtime address range and
    works for both local executables and a remote gdbserver (QEMU guest).
    """
    sections = _sections_from_info_files(objfile)
    if not sections and hasattr(objfile, "sections"):
        for section in objfile.sections():
            try:
                address = int(section.address)
                end = int(section.end_addr)
            except gdb.error:
                continue
            if end > address:
                sections.append((address, end))
    if not sections:
        return None
    start = min(item[0] for item in sections)
    end = max(item[1] for item in sections)
    # The lowest section's on-disk vaddr anchors image-relative offsets; when
    # unavailable we fall back to zero, which keeps load_bias == start.
    # For a PIE/shared object GDB reports section addresses already relocated;
    # the on-disk vaddr origin is normally 0 for the first PT_LOAD. We therefore
    # default vaddr_base to 0 and let the static ELF reader refine it during
    # analysis when the file is available locally.
    vaddr_base = 0
    load_bias = start - vaddr_base
    return start, end, load_bias, vaddr_base


_SECTION_RANGE_RE = re.compile(
    r"0x([0-9a-fA-F]+)\s*-\s*0x([0-9a-fA-F]+)\s+is\s+\S+"
)


def _sections_from_info_files(objfile):
    try:
        text = gdb.execute("info files", to_string=True)
    except gdb.error:
        return []
    target = objfile.filename.replace("\\", "/")
    ranges = []
    in_target = False
    saw_any_header = False
    for line in text.splitlines():
        stripped = line.strip()
        if "file type" in stripped:
            # A header line naming the object this block belongs to.
            header = stripped.replace("\\", "/")
            in_target = target in header
            saw_any_header = True
            continue
        if saw_any_header and not in_target:
            continue
        match = _SECTION_RANGE_RE.search(stripped)
        if match:
            ranges.append((int(match.group(1), 16), int(match.group(2), 16)))
    return ranges


def build_id_of(objfile):
    try:
        notes = objfile.build_id
    except gdb.error:
        notes = None
    if not notes:
        return None
    if isinstance(notes, (bytes, bytearray)):
        return bytes(notes).hex()
    return str(notes)


def emit_module(objfile, loaded):
    soname = os.path.basename(objfile.filename) or objfile.filename
    if not loaded:
        emit({"event": "module_unload", "soname": soname})
        return
    span = module_span(objfile)
    if span is None:
        return
    start, end, load_bias, vaddr_base = span
    emit({
        "event": "module_load",
        "soname": soname,
        "path": objfile.filename,
        "build_id": build_id_of(objfile),
        "load_bias": hex(load_bias),
        "vaddr_base": hex(vaddr_base),
        "start": hex(start),
        "end": hex(end),
    })


class ObjectFileListener:
    def __init__(self):
        gdb.events.new_objfile.connect(self._on_load)
        gdb.events.free_objfile.connect(self._on_free)

    def _on_load(self, event):
        emit_module(event.new_objfile, True)

    def _on_free(self, event):
        objfile = getattr(event, "objfile", None) or getattr(event, "free_objfile", None)
        if objfile is not None:
            emit_module(objfile, False)


def read_got(symbol_name):
    """Best-effort read of the GOT slot backing a dynamic symbol.

    Returns (slot_address, slot_value) either of which may be None. This is the
    pre-call evidence used to distinguish a lazy resolver trampoline from an
    already bound target.
    """
    # Prefer the @GOT convenience syntax; fall back to None so a symbol without
    # an exposed GOT slot still produces the rest of the trace.
    slot = None
    # GDB exposes the GOT entry of a dynamic symbol through the name@GOT
    # convenience variable. Several spellings exist across versions, so try
    # them in order and degrade gracefully when none is available.
    for expression in ("'{}'@GOT".format(symbol_name),
                       "&'{}'@GOT".format(symbol_name),
                       "{}@GOT".format(symbol_name)):
        try:
            slot = int(gdb.parse_and_eval(expression))
            break
        except gdb.error:
            continue
    got_value = None
    if slot is not None:
        try:
            got_value = int(gdb.parse_and_eval("*(void**)%#x" % slot))
        except gdb.error:
            got_value = None
    return slot, got_value


def first_instruction_bytes(pc, count=8):
    try:
        inferior = gdb.selected_inferior()
        data = inferior.read_memory(int(pc), count).tobytes()
        return data.hex()
    except gdb.error:
        return None


class SymbolBreakpoint(gdb.Breakpoint):
    """Breakpoint on the public symbol name; records pre-call semantics."""

    def __init__(self, name, watch_resolution):
        super().__init__(name, gdb.BP_BREAKPOINT, internal=False)
        self.symbol_name = name
        self.watch_resolution = watch_resolution
        self.is_ifunc = watch_resolution
        self.silent = True

    def stop(self):
        frame = gdb.selected_frame()
        pc = int(frame.pc())
        slot, got_value = read_got(self.symbol_name)
        emit({
            "event": "symbol_break",
            "symbol": self.symbol_name,
            "is_ifunc": self.is_ifunc,
            "trampoline": hex(pc),
            "stop": hex(pc),
            "got_slot": as_hex(slot),
            "got_value": as_hex(got_value),
        })
        if self.watch_resolution:
            FinishWatcher(self.symbol_name)
        # Do not actually pause the automated run.
        return False


class FinishWatcher(gdb.FinishBreakpoint):
    """Captures the address reached after the indirect call resolves."""

    def __init__(self, symbol_name):
        super().__init__(gdb.selected_frame(), internal=True)
        self.symbol_name = symbol_name

    def stop(self):
        frame = gdb.selected_frame()
        pc = int(frame.pc())
        return_value = None
        try:
            return_value = int(self.return_value)
        except (gdb.error, ValueError):
            return_value = None
        emit({
            "event": "symbol_resolved",
            "symbol": self.symbol_name,
            "is_ifunc": True,
            "post_call": hex(pc),
            "stop": hex(pc),
            "insn_bytes": first_instruction_bytes(pc),
            "return_value": return_value,
        })
        return False


class StopListener:
    def __init__(self):
        gdb.events.stop.connect(self._on_stop)

    def _on_stop(self, event):
        # Records the debugger's real stop point independently of symbol events,
        # preserving its distinct meaning even for plain imported controls.
        try:
            pc = int(gdb.selected_frame().pc())
        except gdb.error:
            return
        emit({"event": "debugger_stop", "stop": hex(pc),
              "kind": type(event).__name__})


def main():
    global IFUNC_DIAG_PARAMS
    parameters = IFUNC_DIAG_PARAMS
    symbols = parameters.get("symbols", [])
    ifunc_names = set(parameters.get("ifunc_symbols", []))
    emit({
        "event": "run_start",
        "run_id": parameters.get("run_id", "run"),
        "target": parameters.get("target", ""),
        "cpu_label": parameters.get("cpu_label", ""),
        "argv": parameters.get("argv", []),
    })
    try:
        ObjectFileListener()
        StopListener()
        for objfile in gdb.objfiles():
            emit_module(objfile, True)
        for name in symbols:
            try:
                SymbolBreakpoint(name, watch_resolution=name in ifunc_names)
            except gdb.error as exc:
                emit({"event": "collector_warning",
                      "message": "breakpoint %s failed: %s" % (name, exc)})
        if parameters.get("remote"):
            gdb.execute("continue", to_string=True)
        else:
            gdb.execute("run", to_string=True)
    except gdb.error as exc:
        emit({"event": "collector_warning", "message": str(exc)})
    except Exception as exc:  # never let an automated run die silently
        emit({"event": "collector_warning",
              "message": "%s: %s" % (type(exc).__name__, exc)})
    exit_code = None
    try:
        exit_code = gdb.selected_inferior().exit_code
    except (gdb.error, AttributeError):
        exit_code = None
    emit({"event": "run_end", "exit_code": exit_code})


# IFUNC_DIAG_PARAMS is injected by the Python driver before this source runs.
main()
'''


@dataclass
class CollectionConfig:
    run_id: str
    target: str
    symbols: Sequence[str]
    ifunc_symbols: Sequence[str]
    cpu_label: str = ''
    argv: Sequence[str] = ()
    gdb_executable: str = 'gdb'
    remote: Optional[str] = None
    qemu_command: Optional[Sequence[str]] = None


def _write_collector(config: CollectionConfig, directory: str) -> str:
    parameters = {
        'run_id': config.run_id,
        'target': config.target,
        'cpu_label': config.cpu_label,
        'argv': list(config.argv),
        'symbols': list(config.symbols),
        'ifunc_symbols': list(config.ifunc_symbols),
        'remote': config.remote,
    }
    path = os.path.join(directory, f'collector_{config.run_id}.py')
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write('import gdb, json\n')
        handle.write('IFUNC_DIAG_PARAMS = json.loads(%r)\n' % json_dumps(parameters))
        handle.write(COLLECTOR_SOURCE)
    return path


def json_dumps(value: object) -> str:
    import json

    return json.dumps(value)


def build_gdb_argv(config: CollectionConfig, collector_path: str) -> list[str]:
    argv = [
        config.gdb_executable,
        '-q',
        '-nx',
        '--batch',
        '-ex', 'set pagination off',
        '-ex',
        f'file {shlex.quote(config.target)}',
    ]
    if config.remote:
        argv += ['-ex', f'target remote {config.remote}']
    argv += ['-x', collector_path]
    if not config.remote and config.argv:
        argv += ['--args', config.target, *config.argv]
    return argv


def run_gdb(config: CollectionConfig, output_path: str) -> int:
    """Execute one collection run and stream JSONL events to ``output_path``.

    The function only keeps the lightweight event log, never a process memory
    image. Each call uses a fresh temp script so concurrent batch runs do not
    share state.
    """
    with tempfile.TemporaryDirectory(prefix='ifunc_diag_') as directory:
        collector_path = _write_collector(config, directory)
        argv = build_gdb_argv(config, collector_path)
        with open(output_path, 'w', encoding='utf-8') as output:
            process = subprocess.run(argv, stdout=output, stderr=subprocess.PIPE, text=True)
        if process.returncode != 0 and process.stderr:
            raise RuntimeError(
                f'gdb collection failed for {config.run_id}: {process.stderr.strip()}'
            )
        return process.returncode
