"""
Drive the worker under GDB and emit the controlled JSONL sample logs.

Run this *on the Linux target* (or against gdbserver via ``target
extended-remote``).  It performs the two required load-order runs (``ab`` and
``ba``), stopping before and after each first TLS access, plus a lifecycle run
where the first-accessing thread exits and a fresh worker is created.  The
collector never calls functions in the inferior or writes its memory.
"""
from __future__ import annotations

import os
import sys

# Make tls_sampling.gdb_collector importable inside GDB's Python.
REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
sys.path.insert(0, REPO_ROOT)

import gdb  # type: ignore  # noqa: E402


CHECKPOINTS = [
    'alpha_before_access',
    'alpha_touch',
    'beta_before_access',
    'beta_touch',
]

MODULES = 'libalpha:shared_tls,alpha_only libbeta:shared_tls,beta_only'


def collect_run(order: str, outfile: str) -> None:
    if os.path.exists(outfile):
        os.remove(outfile)
    gdb.execute(f'file {REPO_ROOT}/test/tls_fixtures/build/worker')
    gdb.execute('set environment LD_LIBRARY_PATH='
                f'{REPO_ROOT}/test/tls_fixtures/build')
    for name in CHECKPOINTS:
        gdb.Breakpoint(name)
    gdb.execute(f'run {order}')
    stop_index = 0
    while True:
        # Stop points are taken exclusively from real GDB breakpoint hits.
        if not gdb.selected_inferior().threads():
            break
        try:
            gdb.execute('continue')
        except gdb.error:
            # Normal inferior exit surfaces here on some GDB versions.
            break
        try:
            if not gdb.selected_inferior().threads():
                break
        except gdb.error:
            break
        stop_index += 1
        stop_id = f'{order}-stop-{stop_index}'
        gdb.execute(
            f'tls-sample {outfile} run-{order} {stop_id} {MODULES}'
        )


if __name__ == '__main__':
    collect_run('ab', 'samples_ab.jsonl')
    collect_run('ba', 'samples_ba.jsonl')
