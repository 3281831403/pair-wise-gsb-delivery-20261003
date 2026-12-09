"""Deep, non-timed verification of the archived Lean artifacts.

The 12-second batch path verifies every group with one bundled Pantograph
decision each. This optional command performs the heavier whole-artifact
checks used as additional evidence:

* fresh ``lean`` processes compile the published guarantee and the generated
  namespaced batch file (the same declarations archived in ``evidence.zip``);
* a Pantograph ``frontend.process`` compiles the generated source inside the
  REPL session and reports any kernel/elaboration errors per compilation unit.

It writes ``deep_verification.json`` into the output directory.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .batch import DEFAULT_OUTPUT, GUARANTEE_SOURCE
from .lean_bridge import PantographVerifier, compile_lean_file
from .registry import utc_now_iso


def run_deep_check(output_dir: str | Path = DEFAULT_OUTPUT) -> dict[str, Any]:
    output = Path(output_dir)
    generated = output / "GeneratedBatch.lean"
    started = time.perf_counter()
    report: dict[str, Any] = {
        "schema": "rearrange-lab/deep-verification/1",
        "created_at": utc_now_iso(),
        "lean_cli": {},
        "pantograph_frontend": None,
        "ok": False,
        "elapsed_s": 0.0,
    }

    guarantee_ok, guarantee_output = compile_lean_file(GUARANTEE_SOURCE)
    report["lean_cli"]["guarantee"] = {
        "path": str(GUARANTEE_SOURCE),
        "ok": guarantee_ok,
        "output_tail": guarantee_output[-6000:],
    }

    if generated.is_file():
        batch_ok, batch_output = compile_lean_file(generated)
        report["lean_cli"]["generated_batch"] = {
            "path": str(generated),
            "ok": batch_ok,
            "output_tail": batch_output[-6000:],
        }
    else:
        batch_ok = False
        report["lean_cli"]["generated_batch"] = {
            "path": str(generated), "ok": False, "output_tail": "missing"
        }

    frontend_ok = True
    if generated.is_file():
        source = generated.read_text(encoding="utf-8")
        verifier = PantographVerifier(timeout=300)
        try:
            frontend = verifier.process_source(source)
            report["pantograph_frontend"] = {
                "unit_count": frontend.unit_count,
                "error_count": frontend.error_count,
                "errors": frontend.errors,
            }
            frontend_ok = frontend.error_count == 0
        except Exception as exc:  # noqa: BLE001
            frontend_ok = False
            report["pantograph_frontend"] = {"error": repr(exc)}
        finally:
            verifier.close()

    report["ok"] = guarantee_ok and batch_ok and frontend_ok
    report["elapsed_s"] = round(time.perf_counter() - started, 3)
    (output / "deep_verification.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return report
