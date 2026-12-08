"""
Generate the golden JSONL sample logs consumed by the analyzer unit tests.

The records mirror what ``gdb_collector`` emits at real stop points, but are
produced deterministically so the analysis layer is fully testable on a
machine that cannot run the Linux inferior.  Values are chosen to exercise
every required distinction:

* initial template value vs. runtime value,
* absent instance vs. present instance holding zero,
* incomplete snapshot (UNKNOWN) while other cells stay available,
* same variable name in two modules loaded in opposite orders,
* an exited thread whose id is reused by a brand new worker that has not yet
  touched the variable (no inherited value).
"""
from __future__ import annotations

import json
import os


HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, 'samples')
# Repo-relative paths keep the golden logs portable across checkouts.
REPO_ROOT = os.path.abspath(os.path.join(HERE, '..', '..'))
ALPHA = os.path.relpath(
    os.path.join(HERE, 'build', 'libalpha.so'), REPO_ROOT)
BETA = os.path.relpath(
    os.path.join(HERE, 'build', 'libbeta.so'), REPO_ROOT)
ALPHA = ALPHA.replace(os.sep, '/')
BETA = BETA.replace(os.sep, '/')


class Emitter:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self._seq = 0

    def emit(self, **record) -> None:
        self._seq += 1
        record.setdefault('id', f'rec-{self._seq:06d}')
        self.lines.append(json.dumps(record, sort_keys=True))

    def run(self, run_id: str) -> None:
        self.emit(
            type='run', run_id=run_id, architecture='x86_64', endian='little'
        )

    def image(self, run_id: str, module_id: str, path: str) -> None:
        self.emit(
            type='image', run_id=run_id, module_id=module_id, path=path,
            load_address=0,
        )

    def stop(self, run_id: str, stop_id: str, reason: str) -> None:
        self.emit(type='stop', run_id=run_id, stop_id=stop_id, reason=reason)

    def thread(
        self, run_id: str, stop_id: str, tid: int, fs_base: int
    ) -> None:
        self.emit(
            type='thread', run_id=run_id, stop_id=stop_id, thread_id=tid,
            registers={
                'fs_base': fs_base,
                'rsp': fs_base - 0x800,
                'rbp': fs_base - 0x400,
                'rip': 0x401000 + tid,
            },
        )

    def observation(
        self, run_id: str, stop_id: str, tid: int, module_id: str, state: str
    ) -> None:
        self.emit(
            type='tls_observation', run_id=run_id, stop_id=stop_id,
            thread_id=tid, module_id=module_id, state=state,
        )

    def memory(
        self, run_id: str, stop_id: str, tid: int, module_id: str,
        variable: str, value: int, size: int = 4,
    ) -> None:
        raw = value.to_bytes(size, 'little', signed=True)
        self.emit(
            type='tls_memory', run_id=run_id, stop_id=stop_id, thread_id=tid,
            module_id=module_id, variable=variable,
            address=0, size=size, value_hex=raw.hex(), endian='little',
        )


def scenario_basic() -> str:
    """Two threads, same shared library, different written values."""
    emitter = Emitter()
    run_id = 'run-basic'
    emitter.run(run_id)
    emitter.image(run_id, 'libalpha', ALPHA)

    stop_id = 'basic-stop-1'
    emitter.stop(run_id, stop_id, 'breakpoint alpha_before_access')
    emitter.thread(run_id, stop_id, 1, 0x7000)
    emitter.thread(run_id, stop_id, 2, 0x7100)
    # Neither thread has touched libalpha TLS yet.
    emitter.observation(run_id, stop_id, 1, 'libalpha', 'absent')
    emitter.observation(run_id, stop_id, 2, 'libalpha', 'absent')

    stop_id = 'basic-stop-2'
    emitter.stop(run_id, stop_id, 'breakpoint alpha_after_access')
    emitter.thread(run_id, stop_id, 1, 0x7000)
    emitter.thread(run_id, stop_id, 2, 0x7100)
    for tid, value in ((1, 111), (2, 222)):
        emitter.observation(run_id, stop_id, tid, 'libalpha', 'present')
        emitter.memory(run_id, stop_id, tid, 'libalpha', 'shared_tls', value)
        emitter.memory(
            run_id, stop_id, tid, 'libalpha', 'alpha_only', value + 1000
        )
    return '\n'.join(emitter.lines) + '\n'


def scenario_two_modules(order: str) -> str:
    """Same-named variable in two libs; load/access order reversed per run."""
    emitter = Emitter()
    run_id = f'run-{order}'
    emitter.run(run_id)
    first, second = ('libalpha', 'libbeta') if order == 'ab' else (
        'libbeta', 'libalpha'
    )
    emitter.image(run_id, first, ALPHA if first == 'libalpha' else BETA)
    emitter.image(run_id, second, BETA if second == 'libbeta' else ALPHA)

    stop_id = f'{order}-before'
    emitter.stop(run_id, stop_id, f'breakpoint {first}_before_access')
    emitter.thread(run_id, stop_id, 1, 0x8000)
    emitter.thread(run_id, stop_id, 2, 0x8100)
    # First module: thread 1 has not accessed yet; thread 2 already did and
    # explicitly wrote zero (present zero, not absent).
    emitter.observation(run_id, stop_id, 1, first, 'absent')
    emitter.observation(run_id, stop_id, 2, first, 'present')
    emitter.memory(run_id, stop_id, 2, first, 'shared_tls', 0)
    # Second module untouched by both threads.
    emitter.observation(run_id, stop_id, 1, second, 'absent')
    emitter.observation(run_id, stop_id, 2, second, 'absent')

    stop_id = f'{order}-after'
    emitter.stop(run_id, stop_id, f'breakpoint {second}_after_access')
    emitter.thread(run_id, stop_id, 1, 0x8000)
    emitter.thread(run_id, stop_id, 2, 0x8100)
    values = {
        'libalpha': (1, 2),
        'libbeta': (3, 4),
    }
    for module_id in (first, second):
        v1, v2 = values[module_id]
        for tid, value in ((1, v1), (2, v2)):
            emitter.observation(run_id, stop_id, tid, module_id, 'present')
            emitter.memory(
                run_id, stop_id, tid, module_id, 'shared_tls',
                value if module_id == first else value + 10,
            )
    return '\n'.join(emitter.lines) + '\n'


def scenario_incomplete() -> str:
    """External snapshot drops one cell; everything else must survive."""
    emitter = Emitter()
    run_id = 'run-incomplete'
    emitter.run(run_id)
    emitter.image(run_id, 'libalpha', ALPHA)
    stop_id = 'inc-stop'
    emitter.stop(run_id, stop_id, 'breakpoint partial_snapshot')
    emitter.thread(run_id, stop_id, 1, 0x9000)
    emitter.thread(run_id, stop_id, 2, 0x9100)
    emitter.observation(run_id, stop_id, 1, 'libalpha', 'present')
    emitter.observation(run_id, stop_id, 2, 'libalpha', 'present')
    emitter.memory(run_id, stop_id, 1, 'libalpha', 'shared_tls', 333)
    # Thread 2's shared_tls record is missing entirely -> UNKNOWN, while
    # thread 1's result stays intact.
    return '\n'.join(emitter.lines) + '\n'


def scenario_thread_reuse() -> str:
    """First-accessing thread exits; its tid is reused before first access."""
    emitter = Emitter()
    run_id = 'run-reuse'
    emitter.run(run_id)
    emitter.image(run_id, 'libalpha', ALPHA)

    stop_id = 'reuse-1'
    emitter.stop(run_id, stop_id, 'breakpoint before_exit')
    emitter.thread(run_id, stop_id, 1, 0xA000)
    emitter.thread(run_id, stop_id, 2, 0xA100)
    emitter.observation(run_id, stop_id, 1, 'libalpha', 'present')
    emitter.observation(run_id, stop_id, 2, 'libalpha', 'present')
    emitter.memory(run_id, stop_id, 1, 'libalpha', 'shared_tls', 777)
    emitter.memory(run_id, stop_id, 2, 'libalpha', 'shared_tls', 888)

    # Thread 1 exits; a fresh worker gets tid 1 but has not accessed TLS yet.
    stop_id = 'reuse-2'
    emitter.stop(run_id, stop_id, 'breakpoint new_worker_before_access')
    emitter.thread(run_id, stop_id, 1, 0xB000)
    emitter.thread(run_id, stop_id, 2, 0xA100)
    emitter.observation(run_id, stop_id, 1, 'libalpha', 'absent')
    emitter.observation(run_id, stop_id, 2, 'libalpha', 'present')
    emitter.memory(run_id, stop_id, 2, 'libalpha', 'shared_tls', 888)
    return '\n'.join(emitter.lines) + '\n'


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    payloads = {
        'basic.jsonl': scenario_basic(),
        'order_ab.jsonl': scenario_two_modules('ab'),
        'order_ba.jsonl': scenario_two_modules('ba'),
        'incomplete.jsonl': scenario_incomplete(),
        'thread_reuse.jsonl': scenario_thread_reuse(),
    }
    for name, content in payloads.items():
        with open(os.path.join(OUT, name), 'w', encoding='utf-8') as stream:
            stream.write(content)
        print('wrote', name, content.count('\n'), 'records')


if __name__ == '__main__':
    main()
