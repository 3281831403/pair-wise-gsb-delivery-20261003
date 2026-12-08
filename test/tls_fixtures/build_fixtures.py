"""
Build the Linux x86_64 TLS fixtures with a cross clang.

The fixtures are ordinary ELF objects carrying PT_TLS segments; the analyzer
unit tests consume the checked-in shared objects directly, so this script only
needs to run when the C sources change or on a machine that wants to rebuild.
A native Linux clang works as well as an llvm-mingw cross clang.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys


HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(HERE, 'src')
OUT = os.path.join(HERE, 'build')


def run(cmd: list[str]) -> None:
    print('+', ' '.join(cmd))
    subprocess.check_call(cmd)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--cc', default=os.environ.get('CC', 'clang'))
    parser.add_argument('--target', default='x86_64-pc-linux-gnu')
    parser.add_argument(
        '--no-worker',
        action='store_true',
        help='only build the shared libraries (no pthread/libc available)',
    )
    args = parser.parse_args()

    if shutil.which(args.cc) is None:
        print(f'compiler not found: {args.cc}', file=sys.stderr)
        return 2

    os.makedirs(OUT, exist_ok=True)
    common = [
        args.cc,
        f'--target={args.target}',
        '-shared',
        '-fPIC',
        '-g',
        '-O1',
        # The TLS fixtures are freestanding (no libc references); dropping the
        # CRT lets a cross compiler without Linux runtime objects link them.
        '-nostdlib',
    ]
    run(common + [os.path.join(SRC, 'libalpha.c'), '-o',
                  os.path.join(OUT, 'libalpha.so')])
    run(common + [os.path.join(SRC, 'libbeta.c'), '-o',
                  os.path.join(OUT, 'libbeta.so')])
    if not args.no_worker:
        run([
            args.cc,
            f'--target={args.target}',
            '-g',
            '-O1',
            '-pthread',
            os.path.join(SRC, 'worker.c'),
            '-L', OUT,
            '-lalpha',
            '-lbeta',
            '-Wl,-rpath,$ORIGIN',
            '-o', os.path.join(OUT, 'worker'),
        ])
    return 0


if __name__ == '__main__':
    sys.exit(main())
