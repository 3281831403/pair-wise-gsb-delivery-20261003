from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
CHANNEL_DIR = REPO_ROOT / "quality_sample_channel"
RTL_FILE = CHANNEL_DIR / "rtl" / "quality_sample_channel.v"
TB_FILE = CHANNEL_DIR / "sim" / "tb_quality_sample_channel.v"
BUILD_DIR = CHANNEL_DIR / "build" / "pytest"
PASS_MARKER = "QUALITY_SAMPLE_CHANNEL_TEST_PASS"


def _tool_candidates(tool_name: str) -> list[Path]:
    candidates: list[Path] = []
    which = shutil.which(tool_name)
    if which:
        candidates.append(Path(which))

    toolchain_root = os.environ.get("GSB_TOOLCHAIN_ROOT")
    if toolchain_root:
        candidates.append(
            Path(toolchain_root) / "cad" / "oss-cad-suite" / "bin" / f"{tool_name}.exe"
        )

    environment_file = REPO_ROOT / ".gsb-environment.json"
    if environment_file.is_file():
        try:
            environment = json.loads(environment_file.read_text(encoding="utf-8"))
            configured_root = Path(environment.get("toolchain_root", ""))
            if str(configured_root):
                candidates.append(
                    configured_root / "cad" / "oss-cad-suite" / "bin" / f"{tool_name}.exe"
                )
        except (json.JSONDecodeError, OSError):
            pass

    return [path for path in candidates if path.is_file()]


def _run_command(command: list[Path | str], timeout: int) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(part) for part in command],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
        check=False,
    )


@pytest.fixture(scope="module")
def simulation_log() -> str:
    iverilog = next(iter(_tool_candidates("iverilog")), None)
    vvp = next(iter(_tool_candidates("vvp")), None)
    if iverilog is None or vvp is None:
        pytest.skip("Icarus Verilog (iverilog/vvp) is required for this test")

    if not RTL_FILE.is_file() or not TB_FILE.is_file():
        pytest.fail("quality_sample_channel RTL or testbench is missing")

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    vvp_file = BUILD_DIR / "tb_quality_sample_channel.vvp"
    if vvp_file.exists():
        vvp_file.unlink()

    compile_command: list[Path | str] = [iverilog]
    ivl_library = iverilog.parent.parent / "lib" / "ivl"
    if ivl_library.is_dir():
        compile_command.extend(["-B", ivl_library])
    compile_command.extend(
        ["-g2012", "-Wall", "-o", vvp_file, TB_FILE, RTL_FILE]
    )

    compile_result = _run_command(compile_command, timeout=60)
    compile_output = f"{compile_result.stdout}\n{compile_result.stderr}"
    has_compiler_error = re.search(r"(?im)(?:^|\s)error(?:\s*:|%)", compile_output) is not None
    if not vvp_file.is_file() or (
        compile_result.returncode != 0 and has_compiler_error
    ):
        pytest.fail(
            "Icarus compilation failed:\n"
            f"stdout:\n{compile_result.stdout}\n"
            f"stderr:\n{compile_result.stderr}"
        )

    simulation_result = _run_command([vvp, "-M", "-", vvp_file], timeout=120)
    log = f"{simulation_result.stdout}\n{simulation_result.stderr}"
    (BUILD_DIR / "simulation.log").write_text(log, encoding="utf-8")

    if simulation_result.returncode != 0 or PASS_MARKER not in log:
        pytest.fail(
            "Quality sample channel simulation failed:\n" + log[-8000:]
        )

    return log


def test_quality_sample_channel_directed_scenarios(simulation_log: str) -> None:
    assert PASS_MARKER in simulation_log
    assert re.search(r"(?m)^ERROR:", simulation_log) is None
    assert simulation_log.count("PASS:") >= 50


def test_quality_sample_channel_sources_present() -> None:
    assert RTL_FILE.is_file()
    assert TB_FILE.is_file()
    rtl = RTL_FILE.read_text(encoding="utf-8")
    assert "module quality_sample_channel" in rtl
    assert "STATE_WAIT" in rtl
    assert "queue_slot" in rtl
