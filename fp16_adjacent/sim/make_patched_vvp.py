"""Create a workspace-local Icarus vvp runtime with a sandbox path workaround.

The relocated OSS CAD Suite build derives its VPI module directory by calling
``GetShortPathNameA`` on ``vvp.exe``.  In the restricted F: workspace/tool
paths that API returns ERROR_ACCESS_DENIED and an empty buffer, so vvp exits
with ``Missing first \\ in exe path!`` before loading a simulation.

This script copies only ``vvp.exe`` and ``libvvp-1.dll`` into the test
directory and patches the single ``GetShortPathNameA`` call in the copy to use
the already-available long-path buffer with ``strcpy``.  The original toolchain
is never modified.
"""

from __future__ import annotations

import argparse
import shutil
import struct
from pathlib import Path


DEFAULT_TOOL_ROOT = Path(
    r"F:\GSB\batches\lowlevel-formal-20261209\tools\cad\oss-cad-suite"
)


def file_offset(section_raw: int, section_va: int, rva: int) -> int:
    return section_raw + (rva - section_va)


def patch_runtime(tool_root: Path, out_dir: Path) -> Path:
    bin_dir = tool_root / "bin"
    dll_src = bin_dir / "libvvp-1.dll"
    exe_src = bin_dir / "vvp.exe"
    if not dll_src.is_file() or not exe_src.is_file():
        raise FileNotFoundError(f"Missing Icarus runtime under {bin_dir}")

    out_dir.mkdir(parents=True, exist_ok=True)
    exe_dst = out_dir / "vvp.exe"
    dll_dst = out_dir / "libvvp-1.dll"
    shutil.copy2(exe_src, exe_dst)
    shutil.copy2(dll_src, dll_dst)

    data = bytearray(dll_dst.read_bytes())

    # PE32+ .text: VA=0x1000, raw pointer=0x600.
    text_va = 0x1000
    text_raw = 0x600

    call_rva = 0x9CEDB
    mov_rcx_rva = 0x9CED2
    mov_r8_rva = 0x9CED5
    strcpy_thunk_rva = 0xC75E0

    call_off = file_offset(text_raw, text_va, call_rva)
    mov_rcx_off = file_offset(text_raw, text_va, mov_rcx_rva)
    mov_r8_off = file_offset(text_raw, text_va, mov_r8_rva)

    expected_call = bytes.fromhex("ff 15 ef 36 29 00")
    expected_mov_rcx = bytes.fromhex("48 89 f1")
    expected_mov_r8 = bytes.fromhex("41 b8 00 10 00 00")

    if data[call_off : call_off + 6] != expected_call:
        raise RuntimeError(
            "Unexpected GetShortPathName call bytes: "
            + data[call_off : call_off + 6].hex(" ")
        )
    if data[mov_rcx_off : mov_rcx_off + 3] != expected_mov_rcx:
        raise RuntimeError("Unexpected mov rcx,rsi bytes")
    if data[mov_r8_off : mov_r8_off + 6] != expected_mov_r8:
        raise RuntimeError("Unexpected mov r8d,0x1000 bytes")

    # mov rcx, rdx  (destination is the short-path stack buffer)
    data[mov_rcx_off : mov_rcx_off + 3] = bytes.fromhex("48 89 d1")

    # mov rdx, rsi; nop; nop; nop  (source is the GetModuleFileName buffer)
    data[mov_r8_off : mov_r8_off + 6] = bytes.fromhex("48 89 f2 90 90 90")

    # call strcpy thunk; nop (replaces call [GetShortPathNameA])
    rel32 = strcpy_thunk_rva - (call_rva + 5)
    data[call_off : call_off + 6] = b"\xE8" + struct.pack("<i", rel32) + b"\x90"

    dll_dst.write_bytes(data)
    print(f"Patched local vvp runtime: {exe_dst}")
    return exe_dst


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tool-root", type=Path, default=DEFAULT_TOOL_ROOT)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path(__file__).resolve().parent / "runtime",
    )
    args = parser.parse_args()
    patch_runtime(args.tool_root, args.out_dir)


if __name__ == "__main__":
    main()
