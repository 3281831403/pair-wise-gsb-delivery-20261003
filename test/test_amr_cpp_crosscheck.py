"""
Cross-check the Python AMR diffusion driver against the independent C++ run.

The C++ reference (test/cpp/amr_diffusion_reference.cpp) is a self-contained
bilinear-quad Poisson solver using the same 3x3 Gauss rule, concentrated
source and Dirichlet conditions as the Python driver.  On identical uniform
meshes the two implementations must agree on the node count and the load
integral (the partition-of-unity sum of the assembled linear form).

The C++ binary is built on demand; if no compiler is available the test is
skipped rather than weakened.
"""
import os
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import mfem.ser as mfem  # noqa: E402
from mfem.common.amr_diffusion import DiffusionAMR  # noqa: E402


HERE = os.path.dirname(os.path.abspath(__file__))
CPP_SOURCE = os.path.join(HERE, "cpp", "amr_diffusion_reference.cpp")


def _have_compiler():
    return shutil.which("g++") is not None or shutil.which("c++") is not None


def _build_and_run(tmp_path, rounds):
    compiler = shutil.which("g++") or shutil.which("c++")
    binary = tmp_path / "amr_ref"
    compile_cmd = [
        compiler,
        "-std=c++17",
        "-O2",
        CPP_SOURCE,
        "-o",
        str(binary),
    ]
    compile_result = subprocess.run(
        compile_cmd, capture_output=True, text=True, timeout=300
    )
    assert compile_result.returncode == 0, compile_result.stderr
    run_result = subprocess.run(
        [str(binary), str(rounds)], capture_output=True, text=True, timeout=180
    )
    assert run_result.returncode == 0, run_result.stderr
    rows = []
    for line in run_result.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or line.startswith("round"):
            continue
        parts = line.split()
        rows.append(
            {
                "round": int(parts[0]),
                "divisions": int(parts[1]),
                "elements": int(parts[2]),
                "nodes": int(parts[3]),
                "free_dofs": int(parts[4]),
                "load_integral": float(parts[5]),
                "max_solution": float(parts[6]),
            }
        )
    return rows


@pytest.mark.skipif(not _have_compiler(), reason="no C++ compiler available")
def test_python_matches_independent_cpp_run(tmp_path):
    rounds = 3
    cpp_rows = _build_and_run(tmp_path, rounds)
    assert len(cpp_rows) == rounds

    # Same uniform 8 -> 16 -> 32 grid progression in Python.
    driver = DiffusionAMR(mfem, order=1, history=rounds)
    python_rows = []
    for index in range(rounds):
        report = driver.run_uniform_round(label="uniform-%d" % index)
        snapshot = driver.sampler.latest()
        python_rows.append(
            {
                "round": report.sequence,
                "elements": report.num_elements,
                "nodes": report.num_vertices,
                "dofs": report.num_dofs,
                "load_integral": snapshot.load_integral,
                "max_solution": report.max_solution,
            }
        )

    for cpp, py in zip(cpp_rows, python_rows):
        assert py["round"] == cpp["round"]
        # Structural sizes must match exactly.
        assert py["elements"] == cpp["elements"]
        assert py["nodes"] == cpp["nodes"]
        assert py["dofs"] == cpp["nodes"]
        # The assembled source load must match to assembly tolerance.
        assert py["load_integral"] == pytest.approx(
            cpp["load_integral"], rel=1e-10, abs=1e-10
        )
        # Independent solvers on identical meshes must agree on the peak value
        # well below discretization error (looser bound for the 32x32 round).
        assert py["max_solution"] == pytest.approx(
            cpp["max_solution"], rel=1e-4, abs=1e-4
        )


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-v", "-s"]))
