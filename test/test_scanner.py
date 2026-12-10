import io
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Optional, Sequence

from gateforge.compiler import CompileModule, CompileModuleToString
from gateforge.scanner import ScannerModule, ThreeStateScannerModule


def _CandidateSuiteRoots() -> Sequence[Path]:
    roots = []
    for envName in ("OSS_CAD_SUITE", "OSS_CAD_SUITE_DIR", "GATEFORGE_OSS_CAD_SUITE"):
        value = os.environ.get(envName)
        if value:
            roots.append(Path(value))
    roots.append(Path("/opt/oss-cad-suite"))
    roots.extend((
        Path("E:/GSB/lowlevel-formal-20261209/tools/cad/oss-cad-suite"),
        Path("F:/GSB/batches/lowlevel-formal-20261209/tools/cad/oss-cad-suite"),
    ))
    for base in (Path("E:/GSB"), Path("F:/GSB/batches")):
        try:
            if base.exists():
                roots.extend(base.glob("lowlevel-formal-*/tools/cad/oss-cad-suite"))
        except OSError:
            pass
    return roots


def _FindExecutable(name: str, roots: Sequence[Path], subdir: str) -> Optional[Path]:
    path = shutil.which(name)
    if path:
        return Path(path)
    for root in roots:
        candidate = root / subdir / name
        try:
            if candidate.exists():
                return candidate
        except OSError:
            pass
    return None


class TestScanner(unittest.TestCase):

    def test_compiles_without_warnings(self):
        output = io.StringIO()
        result = CompileModule(ThreeStateScannerModule, output)
        self.assertEqual(result.warnings, [])

        verilog = output.getvalue()
        self.assertIn("module ThreeStateScannerModule", verilog)
        self.assertIn("always @(posedge clk)", verilog)
        self.assertIn("reg[2:0] state;", verilog)
        self.assertIn("reg[1:0] fsm;", verilog)
        self.assertNotIn("always_latch", verilog)

    def test_alias_compiles(self):
        verilog = CompileModuleToString(ScannerModule)
        self.assertIn("module ScannerModule", verilog)

    def test_checked_in_verilog_is_current(self):
        expected = CompileModuleToString(ThreeStateScannerModule)
        checkedIn = Path(__file__).resolve().parents[1] / "scanner.v"
        self.assertEqual(checkedIn.read_text(encoding="utf-8"), expected)


class TestScannerRtl(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.roots = _CandidateSuiteRoots()
        cls.ivlpp = _FindExecutable("ivlpp.exe", cls.roots, "lib/ivl")
        cls.ivl = _FindExecutable("ivl.exe", cls.roots, "lib/ivl")
        cls.vvp = _FindExecutable("vvp.exe", cls.roots, "bin")
        cls.yosys = _FindExecutable("yosys.exe", cls.roots, "bin")
        cls.verilator = _FindExecutable("verilator_bin.exe", cls.roots, "bin")

        cls.suiteRoot = None
        for root in cls.roots:
            if all(p is not None and root in p.parents
                   for p in (cls.ivlpp, cls.ivl, cls.vvp)):
                cls.suiteRoot = root
                break
        if cls.suiteRoot is None:
            for root in cls.roots:
                if (root / "lib/ivl/ivlpp.exe").exists() and (root / "bin/vvp.exe").exists():
                    cls.suiteRoot = root
                    cls.ivlpp = root / "lib/ivl/ivlpp.exe"
                    cls.ivl = root / "lib/ivl/ivl.exe"
                    cls.vvp = root / "bin/vvp.exe"
                    break

        if cls.suiteRoot is None:
            raise unittest.SkipTest("Icarus Verilog simulation tools were not found")
        if cls.yosys is None:
            candidate = cls.suiteRoot / "bin/yosys.exe"
            cls.yosys = candidate if candidate.exists() else None
        if cls.verilator is None:
            candidate = cls.suiteRoot / "bin/verilator_bin.exe"
            cls.verilator = candidate if candidate.exists() else None

    def _BuildDir(self) -> Path:
        return Path(tempfile.mkdtemp(prefix="gateforge_scanner_"))

    def _PrepareRtl(self, buildDir: Path) -> None:
        (buildDir / "dut.v").write_text(
            CompileModuleToString(ThreeStateScannerModule), encoding="utf-8")
        shutil.copyfile(Path(__file__).with_name("scanner_tb.v"), buildDir / "scanner_tb.v")

        libDir = self.suiteRoot / "lib/ivl"
        binDir = self.suiteRoot / "bin"
        for name, sourceDir in (
                ("vvp.tgt", libDir),
                ("system.vpi", libDir),
                ("libvvp-1.dll", binDir)):
            source = sourceDir / name
            if source.exists():
                shutil.copyfile(source, buildDir / name)

    def _Run(self, args: Sequence[Path | str], buildDir: Path, *,
             stdin: Optional[str] = None) -> subprocess.CompletedProcess:
        return subprocess.run([str(arg) for arg in args], cwd=buildDir, input=stdin,
                              text=True, capture_output=True, check=False)

    def test_rtl_simulation(self):
        buildDir = self._BuildDir()
        self._PrepareRtl(buildDir)

        ppFile = buildDir / "preprocessed.v"
        result = self._Run(
            [self.ivlpp, "-L", "-o", ppFile, "dut.v", "scanner_tb.v"], buildDir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(ppFile.exists())

        preprocessed = ppFile.read_text(encoding="utf-8")
        result = self._Run(
            [self.ivl, "-C", self.suiteRoot / "lib/ivl/vvp.conf", "-"],
            buildDir, stdin=preprocessed)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue((buildDir / "a.out").exists())

        result = self._Run(
            [self.vvp, "-M", "-", "-m", buildDir / "system.vpi", "a.out"], buildDir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS", result.stdout)
        self.assertNotIn("FAIL:", result.stdout)
        match = re.search(r"RESULT samples=(\d+) faults=(\d+) pass=(\d+) errors=(\d+)",
                          result.stdout)
        self.assertIsNotNone(match)
        self.assertEqual(int(match.group(4)), 0)

    def test_rtl_synthesis(self):
        if self.yosys is None:
            self.skipTest("Yosys was not found")

        buildDir = self._BuildDir()
        self._PrepareRtl(buildDir)
        script = ("read_verilog dut.v; "
                  "hierarchy -check -top ThreeStateScannerModule; "
                  "proc; opt; check; stat")
        result = self._Run([self.yosys, "-Q", "-p", script], buildDir)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Found and reported 0 problems", result.stdout)
        self.assertNotIn("$latch", result.stdout)

    def test_rtl_verilator_lint(self):
        if self.verilator is None:
            self.skipTest("Verilator was not found")

        buildDir = self._BuildDir()
        self._PrepareRtl(buildDir)
        env = os.environ.copy()
        env["VERILATOR_ROOT"] = str(self.suiteRoot / "share/verilator")
        result = subprocess.run([
            str(self.verilator), "--lint-only", "-Wall", "-Wno-fatal",
            "-Wno-DECLFILENAME", "--top-module", "ThreeStateScannerModule", "dut.v"
        ], cwd=buildDir, env=env, text=True, capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("%Warning", result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
