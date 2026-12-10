import io
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, ".")

from gateforge.compiler import CompileModule, CompileModuleToString
from gateforge.timestamp_recorder import TimestampRecorder
from test.iverilog_runner import BIN_DIR
from test.iverilog_runner import run_verilog


BUILD_DIR = Path("build_iv")
MODULE_VERILOG = BUILD_DIR / "TimestampRecorder.v"
TESTBENCH = Path("test/timestamp_recorder_tb.v")
REORDER_TESTBENCH = Path("test/timestamp_reorder_tb.v")


class TestTimestampRecorder(unittest.TestCase):

    def test_compiles_without_warnings(self):
        output = io.StringIO()
        result = CompileModule(TimestampRecorder, output, moduleName="TimestampRecorder")
        self.assertEqual(result.warnings, [])
        text = output.getvalue()
        self.assertIn("module TimestampRecorder", text)

    def test_parameterization(self):
        def narrow():
            TimestampRecorder(coarseWidth=4, fineWidth=3, depth=2)

        text = CompileModuleToString(narrow)
        self.assertIn("input wire[3:0] TS_COARSE_IN", text)
        self.assertIn("input wire[2:0] TS_FINE_IN", text)
        self.assertIn("reg[3:0] TS_COARSE_MEM[1:0]", text)

    def test_rejects_non_power_of_two_depth(self):
        with self.assertRaises(ValueError):
            TimestampRecorder(depth=3)
        with self.assertRaises(ValueError):
            TimestampRecorder(depth=0)

    def test_iverilog_behavior(self):
        BUILD_DIR.mkdir(exist_ok=True)
        output = io.StringIO()
        CompileModule(TimestampRecorder, output, moduleName="TimestampRecorder")
        MODULE_VERILOG.write_text(output.getvalue())

        sim = run_verilog(
            [MODULE_VERILOG, TESTBENCH],
            BUILD_DIR,
            "timestamp_recorder",
        )
        print(sim.stdout)
        self.assertEqual(sim.returncode, 0, msg=sim.stdout)
        self.assertIn("TIMESTAMP RECORDER ALL TESTS PASSED", sim.stdout)
        self.assertTrue((BUILD_DIR / "timestamp_recorder.vcd").exists())

    def test_coarse_reorder_binding(self):
        BUILD_DIR.mkdir(exist_ok=True)
        output = io.StringIO()
        CompileModule(TimestampRecorder, output, moduleName="TimestampRecorder")
        MODULE_VERILOG.write_text(output.getvalue())

        sim = run_verilog(
            [MODULE_VERILOG, REORDER_TESTBENCH],
            BUILD_DIR,
            "timestamp_reorder",
        )
        print(sim.stdout)
        self.assertEqual(sim.returncode, 0, msg=sim.stdout)
        self.assertIn("REORDER TESTS PASSED", sim.stdout)

    def test_synthesis_has_no_latches(self):
        # ABC (technology mapping) is blocked by the sandbox, but the generic
        # RTL synthesis passes are enough to prove every storage element is a
        # clocked flip-flop and no combinational latch is inferred.
        BUILD_DIR.mkdir(exist_ok=True)
        output = io.StringIO()
        CompileModule(TimestampRecorder, output, moduleName="TimestampRecorder")
        MODULE_VERILOG.write_text(output.getvalue())

        script = BUILD_DIR / "synth_noabc.ys"
        script.write_text(
            f"read_verilog {MODULE_VERILOG}\n"
            "proc\nopt -full\nfsm\nopt -full\nmemory\nopt -full\nstat\n"
        )
        proc = subprocess.run(
            [str(BIN_DIR / "yosys.exe"), "-s", str(script)],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stdout)
        # No latch cell may appear in the synthesized generic netlist.
        self.assertNotIn("$dlatch", proc.stdout)
        self.assertIn("$dffe", proc.stdout)


if __name__ == "__main__":
    unittest.main()
