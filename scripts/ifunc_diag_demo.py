#!/usr/bin/env python
#-------------------------------------------------------------------------------
# scripts/ifunc_diag_demo.py
#
# Dependency-free smoke demo that fabricates two JSONL execution traces for the
# same test ELF under two CPU-feature profiles, then runs the real ingestion,
# comparison and reporting code. It lets a maintainer see the exact output and
# the [ELF]/[TRACE]/[INFER] evidence tags without needing a guest or QEMU.
#
# Eli Bendersky (eliben@gmail.com)
# This code is in the public domain
#-------------------------------------------------------------------------------
import json
import os
import sys

sys.path[0:0] = ['.']

from ifunc_diag.compare import compare_runs
from ifunc_diag.ingest import load_trace
from ifunc_diag.report import render_comparison_report, render_run_report


def trace(run_id, cpu, module_start, impl_offset, insn, return_value):
    end = module_start + 0x80000
    return [
        json.dumps({
            'event': 'run_start', 'run_id': run_id, 'cpu_label': cpu,
            'target': './demo_ifunc', 'argv': ['./demo_ifunc'],
        }),
        json.dumps({
            'event': 'module_load', 'soname': 'libc.so.6',
            'path': '/lib/x86_64-linux-gnu/libc.so.6',
            'build_id': 'deadbeef', 'load_bias': hex(module_start),
            'vaddr_base': '0x0', 'start': hex(module_start),
            'end': hex(end),
        }),
        # Ordinary imported control symbol, still on its PLT trampoline.
        json.dumps({
            'event': 'symbol_break', 'symbol': 'puts',
            'trampoline': hex(module_start + 0x10080),
            'stop': hex(module_start + 0x10080),
            'got_slot': hex(0x2018),
            'got_value': hex(module_start + 0x10080),
        }),
        # IFUNC: pre-call trampoline, then the selected implementation.
        json.dumps({
            'event': 'symbol_break', 'symbol': 'memcpy',
            'is_ifunc': True,
            'trampoline': hex(module_start + 0x10050),
            'stop': hex(module_start + 0x10050),
            'got_slot': hex(0x2010),
            'got_value': hex(module_start + 0x10050),
        }),
        json.dumps({
            'event': 'symbol_resolved', 'symbol': 'memcpy',
            'is_ifunc': True,
            'post_call': hex(module_start + impl_offset),
            'stop': hex(module_start + impl_offset),
            'insn_bytes': insn, 'return_value': return_value,
        }),
        json.dumps({'event': 'run_end', 'exit_code': 0}),
    ]


def main():
    # Both runs return the same value, yet enter different implementations -
    # exactly the case where comparing return values alone would mislead.
    run_a = load_trace(trace('qemu-baseline', 'baseline', 0x700000, 0x3000,
                             '0f10c1', 7))
    run_b = load_trace(trace('qemu-avx', 'avx512', 0x800000, 0x9000,
                             'c5f877c0', 7))

    print(render_run_report(run_a))
    print()
    print(render_run_report(run_b))
    print()
    print(render_comparison_report(compare_runs(run_a, run_b)))
    print()
    print('demo artifacts are in-memory only; nothing was written to disk')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
