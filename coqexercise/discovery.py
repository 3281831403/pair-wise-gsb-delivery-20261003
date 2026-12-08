"""Locate the real Coq toolchain (``coqtop`` / ``coqc``) and its library.

Resolution order for an executable name:

1. the matching environment variable (``COQTOP`` / ``COQC``);
2. ``PATH`` lookup;
3. a relocated toolchain shipped next to this workspace
   (``<batch-root>/tools/rocq/bin``), found by walking upwards from the
   package and the current working directory;
4. a few conventional install locations.

When the executable lives under a relocated ``rocq`` prefix, the Coq library
environment variables are pointed at the matching ``lib/coq`` tree so that
``Require Import List`` works without a system-wide Coq install.
"""

from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class CoqToolchain:
    coqtop: Path
    coqc: Path
    env: dict[str, str]

    def as_dict(self) -> dict[str, str]:
        return {"coqtop": str(self.coqtop), "coqc": str(self.coqc)}


def _candidate_roots() -> list[Path]:
    roots: list[Path] = []
    seen: set[Path] = set()

    def add(path: Path) -> None:
        try:
            resolved = path.resolve()
        except OSError:
            return
        if resolved not in seen:
            seen.add(resolved)
            roots.append(resolved)

    add(Path.cwd())
    add(Path(__file__).resolve().parent)
    for base in (Path.cwd(), Path(__file__).resolve().parent):
        for parent in [base, *base.parents]:
            add(parent)
    for env_name in ("GSB_ROOT", "LOWLEVEL_FORMAL_ROOT"):
        value = os.environ.get(env_name)
        if value:
            add(Path(value))
    return roots


def _find_exe(name: str, env_var: str) -> Path | None:
    env_value = os.environ.get(env_var)
    if env_value:
        candidate = Path(env_value)
        if candidate.is_file():
            return candidate
        found = shutil.which(env_value)
        if found:
            return Path(found)

    found = shutil.which(name)
    if found:
        return Path(found)

    exe_name = name + (".exe" if os.name == "nt" and not name.endswith(".exe") else "")
    for root in _candidate_roots():
        for rel in (
            Path("tools") / "rocq" / "bin" / exe_name,
            Path("tools") / "coq" / "bin" / exe_name,
            Path("rocq") / "bin" / exe_name,
        ):
            candidate = root / rel
            if candidate.is_file():
                return candidate
    for conventional in (
        Path(r"E:\GSB\lowlevel-formal-20261209\tools\rocq\bin") / exe_name,
        Path("/usr/bin") / name,
        Path("/usr/local/bin") / name,
        Path.home() / ".nix-profile" / "bin" / name,
    ):
        if conventional.is_file():
            return conventional
    return None


def _coq_env_for(coqtop: Path) -> dict[str, str]:
    env = os.environ.copy()
    bin_dir = coqtop.parent
    prefix = bin_dir.parent
    coqlib = prefix / "lib" / "coq"
    coqcorelib = prefix / "lib" / "coq-core"
    ocamlpath = prefix / "lib"
    if coqlib.is_dir() and not env.get("COQLIB"):
        env["COQLIB"] = str(coqlib)
    if coqcorelib.is_dir() and not env.get("COQCORELIB"):
        env["COQCORELIB"] = str(coqcorelib)
    if ocamlpath.is_dir() and not env.get("OCAMLPATH"):
        env["OCAMLPATH"] = str(ocamlpath)
    return env


def discover_toolchain() -> CoqToolchain:
    coqtop = _find_exe("coqtop", "COQTOP")
    coqc = _find_exe("coqc", "COQC")
    if coqtop is None:
        raise FileNotFoundError(
            "无法找到 coqtop；请设置 COQTOP 环境变量或把 Coq/Rocq bin 目录加入 PATH。"
        )
    if coqc is None:
        coqc = coqtop.with_name("coqc" + (".exe" if os.name == "nt" else ""))
        if not coqc.is_file():
            raise FileNotFoundError(
                "无法找到 coqc；请设置 COQC 环境变量或把 Coq/Rocq bin 目录加入 PATH。"
            )
    return CoqToolchain(coqtop=coqtop, coqc=coqc, env=_coq_env_for(coqtop))


def coq_version(executable: Path, env: dict[str, str] | None = None, timeout: float = 15.0) -> str:
    """Return the first version line printed by ``<exe> --version``."""
    import subprocess

    proc = subprocess.run(
        [str(executable), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env or os.environ.copy(),
        timeout=timeout,
        check=False,
    )
    output = (proc.stdout or "") + (proc.stderr or "")
    for line in output.splitlines():
        if "Coq Proof Assistant" in line or "Rocq Proof Assistant" in line or "version" in line.lower():
            return line.strip()
    return output.strip().splitlines()[0] if output.strip() else "unknown Coq"


def _is_windows() -> bool:
    return os.name == "nt" or sys.platform.startswith("win")
