from pathlib import Path
import unittest
from unittest.mock import patch

from gateforge.verilator import SimulationModel


class FakeLib:

    def __init__(self):
        self.time = 0
        self.values = {"a": 0, "b": 0, "out": 0}
        self.evalCount = 0
        self.dumpCount = 0

        def Eval(ctx):
            self.evalCount += 1
            self.values["out"] = self.values["a"] ^ self.values["b"]

        def TimeInc(ctx, add):
            self.time += add

        def DumpVcd(ctx):
            self.dumpCount += 1

        self.Construct = lambda: 1
        self.Destruct = lambda ctx: None
        self.Eval = Eval
        self.TimeInc = TimeInc
        self.OpenVcd = lambda ctx, path: None
        self.CloseVcd = lambda ctx: None
        self.DumpVcd = DumpVcd


    def __getattr__(self, name):
        for prefix, isGetter in (("GateForge_Get_", True), ("GateForge_Set_", False)):
            if name.startswith(prefix):
                portName = name[len(prefix):]
                if isGetter:
                    return lambda ctx: self.values[portName]
                return lambda ctx, value: self.values.__setitem__(portName, value)
        raise AttributeError(name)


class TestSimulationTime(unittest.TestCase):

    def setUp(self):
        self.lib = FakeLib()
        patchCtx = patch("gateforge.verilator.ctypes.CDLL", return_value=self.lib)
        patchCtx.start()
        self.addCleanup(patchCtx.stop)
        self.sim = SimulationModel(moduleName="Test", buildDir=Path("."),
                                   portNames=["a", "b", "out"])
        self.ports = self.sim.ports
        self.sim.OpenVcd("test.vcd")


    def test_combinational_change_between_edges(self):
        self.ports.a = 0
        self.ports.b = 0
        self.sim.Eval()
        self.sim.DumpVcd()
        self.assertEqual(self.lib.time, 0)

        self.sim.TimeInc(10)
        self.sim.Eval()
        self.sim.DumpVcd()
        self.assertEqual(self.lib.time, 10)

        self.ports.a = 1
        self.sim.Eval()
        self.sim.DumpVcd()
        self.assertEqual(self.lib.time, 11)
        self.assertEqual(self.ports.out, 1)

        self.sim.TimeInc(10)
        self.assertEqual(self.lib.time, 20)
        self.ports.b = 1
        self.sim.Eval()
        self.sim.DumpVcd()
        self.assertEqual(self.lib.time, 20)
        self.assertEqual(self.ports.out, 0)


    def test_duplicate_observation_is_ignored(self):
        self.ports.a = 1
        self.sim.Eval()
        self.sim.DumpVcd()
        dumpCount = self.lib.dumpCount
        self.sim.DumpVcd()
        self.assertEqual(self.lib.dumpCount, dumpCount)


    def test_repeated_same_value_does_not_add_sample(self):
        self.ports.a = 1
        self.sim.Eval()
        time = self.lib.time
        self.ports.a = 1
        self.sim.Eval()
        self.assertEqual(self.lib.time, time)


    def test_cancelled_input_change_does_not_add_sample(self):
        self.ports.a = 0
        self.sim.Eval()
        self.sim.DumpVcd()
        self.ports.a = 1
        self.ports.a = 0
        self.sim.Eval()
        self.assertEqual(self.lib.time, 0)


if __name__ == "__main__":
    unittest.main()
