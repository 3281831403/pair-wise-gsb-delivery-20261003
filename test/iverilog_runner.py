"""Minimal Icarus Verilog runner that works inside the restricted sandbox.

The ``iverilog`` driver and ``vvp`` launcher derive tool paths from their own
executable location, which the sandbox presents in a form they reject. The
underlying tools (``ivlpp`` preprocessor, ``ivl`` compiler and ``vvp`` runtime)
work fine when invoked directly, so this helper drives them explicitly.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


# Default tool location; override with OSS_CAD_SUITE for other machines.
OSS_CAD = Path(os.environ.get(
    "OSS_CAD_SUITE",
    r"F:\GSB\batches\lowlevel-formal-20261209\tools\cad\oss-cad-suite",
))
IVL_DIR = OSS_CAD / "lib" / "ivl"
BIN_DIR = OSS_CAD / "bin"
LIB_DIR = OSS_CAD / "lib"


@dataclass
class IvResult:
    returncode: int
    stdout: str
    stderr: str


def _run(args: list[str]) -> IvResult:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(
        [str(IVL_DIR), str(BIN_DIR), str(LIB_DIR), env.get("PATH", "")]
    )
    proc = subprocess.run(
        [str(a) for a in args],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    return IvResult(proc.returncode, proc.stdout, proc.stdout)


def run_verilog(
    sources: list[Path],
    build_dir: Path,
    name: str,
    extra_args: list[str] | None = None,
    defines: dict[str, str] | None = None,
) -> IvResult:
    """Compile and simulate a Verilog design plus testbench.

    ``sources`` are compiled together; the testbench is expected to call
    ``$finish`` and report failures through a non-zero ``$fatal``.
    Returns the captured ``vvp`` output (stderr merged into stdout).
    """

    build_dir.mkdir(parents=True, exist_ok=True)
    pp_file = build_dir / f"{name}.pp.v"
    vvp_file = build_dir / f"{name}.vvp"
    conf_file = build_dir / f"{name}.conf"
    # External tools see the real on-disk path, not the sandbox virtual drive.
    vvp_real = vvp_file.resolve()

    pp_args = [IVL_DIR / "ivlpp.exe", "-L"]
    for key, value in (defines or {}).items():
        pp_args.extend(["-D", f"{key}={value}"])
    pp_args.extend(["-o", pp_file, *sources])
    pp = _run(pp_args)
    if pp.returncode != 0:
        raise RuntimeError(f"ivlpp failed:\n{pp.stdout}")

    # Non-synthesis target: keeps testbench initial blocks and system tasks.
    # `out:` is the ivl config directive for the code-generator output file.
    conf_file.write_text(
        f"out:{vvp_real}\n"
        "functor:cprop\n"
        "functor:nodangle\n"
        f"flag:DLL={IVL_DIR / 'vvp.tgt'}\n"
    )

    comp = _run([IVL_DIR / "ivl.exe", "-C", conf_file, pp_file])
    if comp.returncode != 0:
        raise RuntimeError(f"ivl failed:\n{comp.stdout}")

    # `-M -` drops the broken auto-derived VPI search path (the launcher cannot
    # parse its own sandboxed exe path); VPI modules are then loaded by full path.
    args = [
        BIN_DIR / "vvp.exe",
        "-M",
        "-",
        "-m",
        IVL_DIR / "system.vpi",
        "-m",
        IVL_DIR / "v2009.vpi",
    ]
    if extra_args:
        args.extend(extra_args)
    args.append(vvp_file)
    sim = _run(args)
    return sim
