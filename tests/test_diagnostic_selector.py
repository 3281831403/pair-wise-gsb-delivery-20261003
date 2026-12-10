import os
import re
import shutil
import struct
import subprocess
import tempfile
from functools import lru_cache
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl" / "diagnostic_selector.v"
TESTBENCH = ROOT / "tb" / "tb_diagnostic_selector.v"


def tool_path(name):
    return shutil.which(name) or shutil.which(name + ".exe")


def run_command(command, timeout=180, env=None):
    return subprocess.run(
        command,
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        check=False,
    )


def oss_cad_root(executable):
    path = Path(executable).resolve()
    if path.parent.name == "bin" and (path.parents[1] / "lib" / "ivl").is_dir():
        return path.parents[1]
    return None


def compile_testbench(width, tmp_path):
    iverilog = tool_path("iverilog")
    if not iverilog:
        pytest.skip("iverilog is not available")

    output = tmp_path / f"diagnostic_selector_w{width}.vvp"
    command = [
        iverilog,
        "-g2012",
        "-Wall",
        f"-DWIDTH_OVERRIDE={width}",
        "-o",
        str(output),
        str(TESTBENCH),
        str(RTL),
    ]

    cad_root = oss_cad_root(iverilog)
    if cad_root is not None:
        command[2:2] = [f"-B{cad_root / 'lib' / 'ivl'}"]

    result = run_command(command)
    if not output.exists() or re.search(r"(?im)^\S+:\d+: error:", result.stderr):
        pytest.fail(
            f"Icarus compilation failed for WIDTH={width}\n"
            f"returncode={result.returncode}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return output


def patch_oss_cad_vvp_runtime(vvp_executable):
    vvp_path = Path(vvp_executable)
    dll_path = vvp_path.parent / "libvvp-1.dll"
    if not dll_path.is_file():
        pytest.skip("libvvp-1.dll is not next to vvp")

    runtime_dir = Path(tempfile.mkdtemp(prefix="diagnostic-vvp-runtime-"))
    local_vvp = runtime_dir / "vvp.exe"
    local_dll = runtime_dir / "libvvp-1.dll"
    shutil.copy2(vvp_path, local_vvp)
    shutil.copy2(dll_path, local_dll)

    data = bytearray(local_dll.read_bytes())
    pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
    coff_offset = pe_offset + 4
    section_count = struct.unpack_from("<H", data, coff_offset + 2)[0]
    optional_size = struct.unpack_from("<H", data, coff_offset + 16)[0]
    section_offset = coff_offset + 20 + optional_size

    function_rva = 0x0009CE20
    file_offset = None
    for index in range(section_count):
        header = section_offset + index * 40
        virtual_size, virtual_address, raw_size, raw_pointer = struct.unpack_from(
            "<IIII", data, header + 8
        )
        if virtual_address <= function_rva < virtual_address + max(virtual_size, raw_size):
            file_offset = raw_pointer + (function_rva - virtual_address)
            break

    if file_offset is None or data[file_offset:file_offset + 2] != b"\x41\x54":
        pytest.skip("unsupported relocated Icarus libvvp build for path workaround")

    data[file_offset] = 0xC3
    local_dll.write_bytes(data)
    return local_vvp


@lru_cache(maxsize=1)
def patched_vvp():
    vvp = tool_path("vvp")
    if not vvp:
        pytest.skip("vvp is not available")
    return patch_oss_cad_vvp_runtime(vvp)


def run_verilog_simulation(width, tmp_path):
    simulation = compile_testbench(width, tmp_path)
    vvp = tool_path("vvp")
    if not vvp:
        pytest.skip("vvp is not available")

    env = os.environ.copy()
    result = run_command([vvp, str(simulation)], timeout=240, env=env)
    if result.returncode == 0 and f"TEST PASSED width={width}" in result.stdout:
        return result

    if "Missing first \\ in exe path" not in result.stderr:
        pytest.fail(
            f"Verilog self-check failed for WIDTH={width}\n"
            f"returncode={result.returncode}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )

    patched = patched_vvp()
    patched_env = os.environ.copy()
    patched_env["PATH"] = str(Path(vvp).parent) + os.pathsep + patched_env.get("PATH", "")
    patched_result = run_command([str(patched), str(simulation)], timeout=240, env=patched_env)
    if patched_result.returncode != 0 or f"TEST PASSED width={width}" not in patched_result.stdout:
        pytest.fail(
            f"Patched Verilog self-check failed for WIDTH={width}\n"
            f"returncode={patched_result.returncode}\n"
            f"stdout:\n{patched_result.stdout}\nstderr:\n{patched_result.stderr}"
        )
    return patched_result


@pytest.mark.parametrize("width", [4, 8, 16])
def test_diagnostic_selector_verilog_self_check(width, tmp_path):
    result = run_verilog_simulation(width, tmp_path)
    assert f"TEST PASSED width={width}" in result.stdout


@pytest.mark.parametrize("width", [4, 8, 16])
def test_diagnostic_selector_yosys_structure(width):
    yosys = tool_path("yosys")
    if not yosys:
        pytest.skip("yosys is not available")

    script = f"read_verilog -sv {RTL.as_posix()}; "
    if width != 4:
        script += (
            f"chparam -set WIDTH {width} "
            "-set FAULT_COUNT_WIDTH 16 "
            "-set ACCEPT_COUNT_WIDTH 16 "
            "diagnostic_selector; "
        )
    script += "prep -top diagnostic_selector; stat"

    env = os.environ.copy()
    cad_root = oss_cad_root(yosys)
    if cad_root is not None:
        env["YOSYSHQ_ROOT"] = str(cad_root)

    result = run_command([yosys, "-p", script], timeout=180, env=env)
    combined = result.stdout + result.stderr
    assert result.returncode == 0, combined
    assert "Found and reported 0 problems" in combined
    assert "$dlatch" not in combined
    assert "diagnostic_selector" in combined
