import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from gateforge.compiler import CompileModule
from gateforge.core import RenderOptions
from gateforge.dual_histogram import DualChannelHistogram, render_dual_histogram


TB_PATH = ROOT / "test" / "dual_histogram_tb.v"
FORMAL_PATH = ROOT / "test" / "dual_histogram_formal.v"


def run_command(command, *, timeout=180):
    return subprocess.run(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        check=False,
        cwd=None,
    )


def yosys_statistics(num_bins):
    module_name = f"DualChannelHistogram{num_bins}"
    verilog = render_dual_histogram(
        num_bins=num_bins,
        count_width=8,
        module_name=module_name,
    )
    with tempfile.TemporaryDirectory(prefix="hist-resource-") as temp_dir:
        design_path = Path(temp_dir) / f"histogram_{num_bins}.v"
        design_path.write_text(verilog, encoding="utf-8")
        script = (
            f"read_verilog -sv {design_path.as_posix()}; "
            f"synth -top {module_name} -flatten -noabc; "
            "check; stat"
        )
        result = run_command([shutil.which("yosys") or "yosys", "-p", script])
        if result.returncode != 0:
            raise AssertionError(f"Yosys synthesis failed:\n{result.stdout}")
        return result.stdout


def parse_statistics(log):
    total_match = re.search(r"^\s*(\d+) cells\s*$", log, re.MULTILINE)
    if total_match is None:
        raise AssertionError(f"Cannot parse Yosys cell count:\n{log[-4000:]}")
    cells = {}
    for match in re.finditer(r"^\s*(\d+)\s+(\$_[A-Z0-9_]+)\s*$", log, re.MULTILINE):
        cells[match.group(2)] = int(match.group(1))
    flip_flops = sum(count for name, count in cells.items()
                     if name.startswith("$_SDFF"))
    wire_bits_match = re.search(r"^\s*(\d+) wire bits\s*$", log, re.MULTILINE)
    wire_bits = int(wire_bits_match.group(1)) if wire_bits_match else 0
    return int(total_match.group(1)), flip_flops, wire_bits


def find_icarus_installation():
    candidates = []
    env_root = os.environ.get("ICARUS_ROOT")
    if env_root:
        candidates.append(Path(env_root))
    iverilog = shutil.which("iverilog")
    if iverilog:
        iverilog_path = Path(iverilog).resolve()
        candidates.extend((iverilog_path.parent.parent, iverilog_path.parent))

    for root in candidates:
        lib_dir = root / "lib" / "ivl"
        if not (lib_dir / "ivlpp.exe").exists() and not (lib_dir / "ivlpp").exists():
            continue
        bin_dir = root / "bin"
        vvp_name = "vvp.exe" if os.name == "nt" else "vvp"
        iverilog_name = "iverilog.exe" if os.name == "nt" else "iverilog"
        vvp_path = bin_dir / vvp_name
        iverilog_path = bin_dir / iverilog_name
        vvp = str(vvp_path) if vvp_path.exists() else shutil.which("vvp")
        iverilog_exe = str(iverilog_path) if iverilog_path.exists() else shutil.which("iverilog")
        if Path(vvp).exists() and (lib_dir / "vvp.conf").exists():
            return {
                "root": root,
                "bin": bin_dir,
                "lib": lib_dir,
                "iverilog": iverilog_exe,
                "vvp": vvp,
            }
    return None


def standard_icarus_works():
    iverilog = shutil.which("iverilog")
    vvp = shutil.which("vvp")
    if iverilog is None or vvp is None:
        return False
    with tempfile.TemporaryDirectory(prefix="icarus-smoke-") as temp_dir:
        hello_path = Path(temp_dir) / "hello.v"
        simulation_path = Path(temp_dir) / "hello.vvp"
        hello_path.write_text(
            "module hello; initial begin $display(\"HELLO_ICARUS\"); $finish; end endmodule\n",
            encoding="utf-8",
        )
        compile_result = run_command(
            [iverilog, "-g2012", "-o", str(simulation_path), str(hello_path)],
            timeout=60,
        )
        if compile_result.returncode != 0 or not simulation_path.exists():
            return False
        run_result = run_command([vvp, str(simulation_path)], timeout=60)
        return run_result.returncode == 0 and "HELLO_ICARUS" in run_result.stdout


def icarus_runtime_works():
    return standard_icarus_works() or find_icarus_installation() is not None


def run_icarus_test(design_path, testbench_path, temp_dir):
    standard_simulation = Path(temp_dir) / "histogram_tb_standard.vvp"
    iverilog = shutil.which("iverilog")
    vvp = shutil.which("vvp")
    if iverilog and vvp:
        compile_result = run_command(
            [
                iverilog,
                "-g2012",
                "-Wall",
                "-o",
                str(standard_simulation),
                str(design_path),
                str(testbench_path),
            ],
            timeout=120,
        )
        if compile_result.returncode == 0 and standard_simulation.exists():
            simulation = run_command([vvp, str(standard_simulation)], timeout=120)
            if simulation.returncode == 0 and "DUAL_HISTOGRAM_TB_PASSED" in simulation.stdout:
                return simulation.stdout

    installation = find_icarus_installation()
    if installation is None:
        raise unittest.SkipTest("No usable Icarus installation")

    run_dir = Path(temp_dir) / "ivl-direct"
    run_dir.mkdir(parents=True, exist_ok=True)
    design_pp = run_dir / "design.pp.v"
    testbench_pp = run_dir / "testbench.pp.v"
    shutil.copy2(installation["lib"] / "vvp.conf", run_dir / "vvp.conf")
    shutil.copy2(installation["lib"] / "vvp.tgt", run_dir / "vvp.tgt")

    preprocess_design = run_command(
        [str(installation["lib"] / "ivlpp.exe"), "-o", str(design_pp), str(design_path)],
        timeout=60,
    )
    if preprocess_design.returncode != 0:
        raise AssertionError(preprocess_design.stdout)
    preprocess_testbench = run_command(
        [str(installation["lib"] / "ivlpp.exe"), "-o", str(testbench_pp), str(testbench_path)],
        timeout=60,
    )
    if preprocess_testbench.returncode != 0:
        raise AssertionError(preprocess_testbench.stdout)

    elaborate = subprocess.run(
        [
            str(installation["lib"] / "ivl.exe"),
            "-C", "vvp.conf",
            design_pp.name,
            testbench_pp.name,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=120,
        cwd=str(run_dir),
        check=False,
    )
    if elaborate.returncode != 0 or not (run_dir / "a.out").exists():
        raise AssertionError(elaborate.stdout)

    simulation = run_command(
        [
            installation["vvp"],
            "-M", "-",
            "-M", str(installation["lib"]),
            "-m", "system",
            str(run_dir / "a.out"),
        ],
        timeout=120,
    )
    if simulation.returncode != 0:
        raise AssertionError(simulation.stdout)
    return simulation.stdout


class DualHistogramCompileTests(unittest.TestCase):
    def test_eight_bin_compilation_is_clean_and_classic_verilog(self):
        output = io.StringIO()
        result = CompileModule(
            DualChannelHistogram,
            output,
            renderOptions=RenderOptions(),
            moduleName="DualChannelHistogram",
            moduleKwargs={"num_bins": 8, "count_width": 8},
        )
        self.assertEqual(result.warnings, [])
        verilog = output.getvalue()
        self.assertIn("module DualChannelHistogram(", verilog)
        self.assertIn("reg[7:0] count[7:0];", verilog)
        self.assertIn("always @(posedge clk) begin", verilog)
        self.assertIn("read_valid <= read_request;", verilog)
        self.assertNotIn("always_ff", verilog)
        self.assertNotIn("latch", verilog.lower())

    def test_sixteen_bin_configuration_generates_sixteen_registers(self):
        verilog = render_dual_histogram(
            num_bins=16,
            count_width=8,
            module_name="DualChannelHistogram16",
        )
        self.assertIn("module DualChannelHistogram16(", verilog)
        self.assertIn("input wire[3:0] source0_class", verilog)
        self.assertIn("reg[7:0] count[15:0];", verilog)
        self.assertNotIn("always_ff", verilog)


@unittest.skipUnless(shutil.which("yosys"), "Yosys is required for resource checks")
class DualHistogramResourceTests(unittest.TestCase):
    def test_sixteen_bins_resource_ratio_is_within_limit(self):
        log8 = yosys_statistics(8)
        log16 = yosys_statistics(16)

        cells8, ff8, wires8 = parse_statistics(log8)
        cells16, ff16, wires16 = parse_statistics(log16)

        self.assertIn("Found and reported 0 problems", log16)
        self.assertLessEqual(cells16 / cells8, 2.5)
        self.assertLessEqual(ff16 / ff8, 2.5)
        self.assertLessEqual(wires16 / wires8, 2.5)
        self.assertEqual(ff8, 73)
        self.assertEqual(ff16, 137)


@unittest.skipUnless(
    shutil.which("yosys") and shutil.which("yosys-smtbmc") and shutil.which("z3"),
    "Yosys SMT and Z3 are required for formal equivalence checks",
)
class DualHistogramFormalTests(unittest.TestCase):
    def test_twelve_step_reference_equivalence_passes(self):
        with tempfile.TemporaryDirectory(prefix="hist-formal-") as temp_dir:
            design_path = Path(temp_dir) / "histogram8.v"
            smt_path = Path(temp_dir) / "histogram_formal.smt2"
            design_path.write_text(
                render_dual_histogram(8, 8, "DualChannelHistogram"),
                encoding="utf-8",
            )
            script = (
                f"read_verilog -sv {design_path.as_posix()} {FORMAL_PATH.as_posix()}; "
                "prep -top dual_histogram_formal; "
                "clk2fflogic; "
                f"write_smt2 -wires {smt_path.as_posix()}"
            )
            build = run_command([shutil.which("yosys"), "-p", script], timeout=180)
            self.assertEqual(build.returncode, 0, build.stdout)

            checker = run_command(
                [
                    shutil.which("yosys-smtbmc"),
                    "-s", "z3",
                    "-t", "12",
                    "-m", "dual_histogram_formal",
                    str(smt_path),
                ],
                timeout=180,
            )
            self.assertEqual(checker.returncode, 0, checker.stdout)
            self.assertIn("Status: PASSED", checker.stdout)


@unittest.skipUnless(icarus_runtime_works(), "A working Icarus/VVP runtime is required")
class DualHistogramSimulationTests(unittest.TestCase):
    def test_directed_and_random_testbench_passes(self):
        with tempfile.TemporaryDirectory(prefix="hist-sim-") as temp_dir:
            design_path = Path(temp_dir) / "histogram8.v"
            design_path.write_text(
                render_dual_histogram(8, 8, "DualChannelHistogram"),
                encoding="utf-8",
            )
            output = run_icarus_test(design_path, TB_PATH, temp_dir)
            self.assertIn("DUAL_HISTOGRAM_TB_PASSED", output)
            self.assertNotIn("ERROR:", output)


if __name__ == "__main__":
    unittest.main()
