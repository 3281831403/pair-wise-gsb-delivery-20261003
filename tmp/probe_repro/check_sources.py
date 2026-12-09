"""Run the candidate environments on untouched Windows checkouts."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time


ROOT = Path(__file__).resolve().parent
SOURCES = ROOT / "source-candidates"
BASELINES = ROOT / "native-baselines"
TOOLS = Path("F:/GSB/batches/lowlevel-formal-20261209/tools")
CAD = TOOLS / "cad/oss-cad-suite"
LEAN = TOOLS / "lean/lean-4.33.1-windows/bin"


def environment(source):
    import_roots=[source,source/"src",ROOT/"native-deps"]
    if source.name=="litespi":
        bundle=TOOLS.parent
        import_roots.extend((bundle/"upstream/litex",bundle/"deps/python"))
    return {
        **os.environ,
        "PATH": os.pathsep.join(map(str, (CAD / "bin", CAD / "lib", LEAN,
                                         TOOLS / "rocq/bin", os.environ["PATH"]))),
        "PYTHONPATH": os.pathsep.join(map(str,import_roots)),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        "PYTHONUTF8": "1",
    }


def run(argv, cwd, env, *, timeout=45):
    argv = list(map(str,argv))
    executable = shutil.which(argv[0],path=env["PATH"])
    if executable:
        argv[0] = executable
    started = time.monotonic()
    try:
        process = subprocess.run(argv, cwd=cwd, env=env, timeout=timeout,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
        output, exit_code = process.stdout + process.stderr, process.returncode
    except subprocess.TimeoutExpired as error:
        output = (error.stdout or b"").decode("utf-8", errors="replace") + "\nTimed out\n"
        exit_code = None
    return {"argv": [str(arg) for arg in argv], "cwd": str(cwd), "exit_code": exit_code,
            "elapsed_seconds": round(time.monotonic() - started, 3)}, output


def check(item):
    name, kind, args = item
    source = SOURCES / name
    sandbox = BASELINES / name
    sandbox.mkdir(exist_ok=True, parents=True)
    env = environment(source)
    env["HYPOTHESIS_STORAGE_DIRECTORY"] = str(sandbox / "hypothesis")
    test_args = [str(source / arg) if (source / arg).exists() else arg for arg in args]
    argv = [sys.executable, "-X", "utf8", *test_args]
    if kind == "pytest":
        argv = [sys.executable, "-X", "utf8", "-m", "pytest", "-q", "-p", "no:cacheprovider",
                "--basetemp", str(sandbox / "pytest"), *test_args]
    receipt, output = run(argv, sandbox, env)
    log = sandbox / "baseline.log"
    log.write_text(output, encoding="utf-8")
    status = subprocess.check_output(["git", "status", "--porcelain=v1"], cwd=source, text=True)
    descriptor = json.loads((ROOT / f"source-{name}.json").read_text(encoding="utf-8"))
    descriptor.update(receipt, clean_after=not status, log_file=str(log),
                      log_sha256=hashlib.sha256(log.read_bytes()).hexdigest())
    (sandbox / "baseline.json").write_text(json.dumps(descriptor, ensure_ascii=False, indent=2)+"\n",
                                            encoding="utf-8")
    return name, descriptor["exit_code"], descriptor["elapsed_seconds"], output.splitlines()[-6:]


def main():
    tests = (
        ("pyrtl", "pytest", ["tests/test_memblock.py", "tests/rtllib/test_multipliers.py", "tests/rtllib/test_float.py", "tests/rtllib/test_barrel.py"]),
        ("pymtl3", "pytest", ["-p", "pytest_plugin.pytest_pymtl3", "pymtl3/stdlib/basic_rtl/test/arbiters_test.py", "pymtl3/stdlib/stream/test/queues_test.py"]),
        ("veriloggen", "pytest", ["examples/fifo_rtl/test_fifo_rtl.py", "examples/ram_rtl/test_ram_rtl.py"]),
        ("peakrdl-regblock", "script", ["-c", "from peakrdl_regblock import RegblockExporter; from systemrdl import RDLCompiler; print(RegblockExporter.__name__, RDLCompiler.__name__)"]),
        ("hwt", "script", ["-c", "from hwt.synth import synthesised; from hwt.serializer.verilog import VerilogSerializer; print(VerilogSerializer.__name__)"]),
        ("leanclient", "script", [str(ROOT / "leanclient_live.py")]),
        ("pyleaner", "pytest", ["test/test_lexical_source_diagnostics.py", "test/test_declaration_axioms.py"]),
    )
    with ThreadPoolExecutor(max_workers=3) as pool:
        for outcome in pool.map(check, tests):
            print(json.dumps(outcome, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
