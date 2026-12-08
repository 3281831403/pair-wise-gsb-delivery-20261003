"""
Build and run the ASan lifecycle test for the AMR snapshot protocol.

The native test in test/cpp/amr_sampling_asan.cpp exercises the same
save-before-refinement / read-after-refinement / read-after-release timings as
the Python snapshots.  It must pass under AddressSanitizer + UBSan, proving
the ownership protocol never produces a dangling read.
"""
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
ASAN_SOURCE = os.path.join(HERE, "cpp", "amr_sampling_asan.cpp")


def _have_compiler():
    return shutil.which("g++") is not None or shutil.which("c++") is not None


@pytest.mark.skipif(not _have_compiler(), reason="no C++ compiler available")
def test_asan_lifecycle(tmp_path):
    compiler = shutil.which("g++") or shutil.which("c++")
    binary = tmp_path / "amr_sampling_asan"
    compile_cmd = [
        compiler,
        "-std=c++17",
        "-O1",
        "-g",
        "-fsanitize=address,undefined",
        "-fno-omit-frame-pointer",
        ASAN_SOURCE,
        "-o",
        str(binary),
    ]
    compile_result = subprocess.run(
        compile_cmd, capture_output=True, text=True, timeout=300
    )
    assert compile_result.returncode == 0, compile_result.stderr

    env = dict(os.environ)
    env["ASAN_OPTIONS"] = "detect_leaks=1:abort_on_error=1:halt_on_error=1"
    run_result = subprocess.run(
        [str(binary)], capture_output=True, text=True, timeout=180, env=env
    )
    assert run_result.returncode == 0, (
        run_result.stdout + "\n" + run_result.stderr
    )
    assert "ASAN_LIFECYCLE_OK" in run_result.stdout
    # ASan would print an error block before any failure.
    assert "ERROR: AddressSanitizer" not in run_result.stderr
    assert "runtime error:" not in run_result.stderr


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "-s"]))
