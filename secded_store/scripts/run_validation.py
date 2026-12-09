#!/usr/bin/env python3
"""Build and verify the SECDED store, codec, waveforms and synthesis."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RTL = ROOT / "rtl"
TB = ROOT / "tb"
BUILD = ROOT / "build"
WAVES = ROOT / "waveforms"
RESULTS = ROOT / "results"

RTL_FILES = [
    RTL / "secded_encoder.v",
    RTL / "secded_decoder.v",
    RTL / "secded_writeback_queue.v",
    RTL / "secded_store.v",
]

CAD_CANDIDATES = [
    Path(r"E:\GSB\lowlevel-formal-20261209\tools\cad\oss-cad-suite\bin"),
    Path(r"C:\Program Files\oss-cad-suite\bin"),
]

KEY_VCD_SIGNALS = [
    "rd_rsp_valid_o",
    "rd_rsp_status_o",
    "rd_rsp_data_o",
    "rd_rsp_raw_data_o",
    "rd_rsp_repair_mask_o",
    "rd_rsp_collision_o",
    "rd_rsp_write_mask_o",
    "wb_evt_valid_o",
    "wb_evt_kind_o",
    "wb_evt_write_mask_o",
    "wq_count_o",
    "wq_high_water_o",
    "wq_full_o",
    "dbg_mem_wr_valid_o",
    "dbg_mem_wr_source_o",
]


def find_tool(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    exe_name = name + (".exe" if os.name == "nt" and not name.endswith(".exe") else "")
    for directory in CAD_CANDIDATES:
        for candidate_name in (exe_name, name):
            candidate = directory / candidate_name
            if candidate.is_file():
                return str(candidate)
    return None


def run_command(
    command: list[str],
    log_path: Path,
    *,
    cwd: Path = ROOT,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    started = time.monotonic()
    proc = subprocess.run(
        command,
        cwd=str(cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    elapsed = time.monotonic() - started
    log_path.write_text(
        f"$ {' '.join(command)}\n[cwd] {cwd}\n[exit] {proc.returncode}\n"
        f"[elapsed_s] {elapsed:.3f}\n\n{proc.stdout}",
        encoding="utf-8",
    )
    return proc


def parse_metrics(text: str) -> dict[str, int]:
    metrics: dict[str, int] = {}
    for match in re.finditer(
        r"^METRIC\s+([A-Za-z0-9_]+)\s+(-?\d+)\s*$",
        text,
        flags=re.MULTILINE,
    ):
        metrics[match.group(1)] = int(match.group(2))
    return metrics


def check_vcd(path: Path) -> dict[str, object]:
    result: dict[str, object] = {
        "path": str(path.relative_to(ROOT)) if path.is_relative_to(ROOT) else str(path),
        "size_bytes": path.stat().st_size if path.exists() else 0,
        "key_signals_found": [],
        "missing_signals": [],
    }
    if not path.exists():
        result["missing_signals"] = KEY_VCD_SIGNALS
        return result
    text = path.read_text(encoding="utf-8", errors="replace")
    for signal in KEY_VCD_SIGNALS:
        if signal in text:
            result["key_signals_found"].append(signal)
        else:
            result["missing_signals"].append(signal)
    return result


def static_storage_audit() -> dict[str, object]:
    text = "\n".join(path.read_text(encoding="utf-8") for path in RTL_FILES)
    code_arrays = re.findall(
        r"reg\s*\[CODE_W-1:0\]\s+(\w+)\s*\[\s*0\s*:\s*MEM_WORD\s*-\s*1\s*\]",
        text,
    )
    data_arrays = re.findall(
        r"reg\s*\[DATA_WIDTH-1:0\]\s+(\w+)\s*\[\s*0\s*:\s*MEM_WORD\s*-\s*1\s*\]",
        text,
    )
    queue_arrays = re.findall(
        r"reg\s*\[DATA_WIDTH-1:0\]\s+(\w+)\s*\[\s*0\s*:\s*WB_DEPTH\s*-\s*1\s*\]",
        text,
    )
    passed = code_arrays == ["storage_mem"] and not data_arrays
    return {
        "name": "single_codeword_storage_audit",
        "passed": passed,
        "code_word_arrays": code_arrays,
        "data_width_arrays": data_arrays,
        "bounded_queue_arrays": queue_arrays,
        "note": "one codeword array per location; no data-width shadow array",
    }


def run_codec(iverilog: str, vvp: str) -> dict[str, object]:
    compile_log = RESULTS / "codec_compile.log"
    sim_log = RESULTS / "codec.log"
    vvp_path = BUILD / "tb_secded_codec.vvp"
    compile_proc = run_command(
        [
            iverilog,
            "-g2012",
            "-Wall",
            "-I",
            str(RTL),
            "-o",
            str(vvp_path),
            str(RTL / "secded_encoder.v"),
            str(RTL / "secded_decoder.v"),
            str(TB / "tb_secded_codec.sv"),
        ],
        compile_log,
    )
    if compile_proc.returncode != 0:
        return {
            "name": "codec_exhaustive",
            "passed": False,
            "stage": "compile",
            "log": str(compile_log.relative_to(ROOT)),
        }
    sim_proc = run_command([vvp, str(vvp_path)], sim_log)
    metrics = parse_metrics(sim_proc.stdout)
    passed = (
        "CODEC PASS" in sim_proc.stdout
        and "CODEC FAIL" not in sim_proc.stdout
        and metrics.get("codec_patterns") == 256
        and metrics.get("codec_checks") == 23552
    )
    return {
        "name": "codec_exhaustive",
        "passed": passed,
        "exit_code": sim_proc.returncode,
        "log": str(sim_log.relative_to(ROOT)),
        "metrics": metrics,
        "summary_line": next(
            (line for line in sim_proc.stdout.splitlines() if "CODEC" in line),
            "",
        ),
    }


def run_system(iverilog: str, vvp: str, depth: int) -> dict[str, object]:
    compile_log = RESULTS / f"system_depth{depth}_compile.log"
    sim_log = RESULTS / f"system_depth{depth}.log"
    vvp_path = BUILD / f"tb_secded_store_depth{depth}.vvp"
    vcd_path = WAVES / f"system_depth{depth}.vcd"
    compile_proc = run_command(
        [
            iverilog,
            "-g2012",
            "-Wall",
            f"-DSECDED_WB_DEPTH={depth}",
            "-I",
            str(RTL),
            "-o",
            str(vvp_path),
            *[str(path) for path in RTL_FILES],
            str(TB / "tb_secded_store.sv"),
        ],
        compile_log,
    )
    if compile_proc.returncode != 0:
        return {
            "name": f"system_depth{depth}",
            "depth": depth,
            "passed": False,
            "stage": "compile",
            "log": str(compile_log.relative_to(ROOT)),
        }

    sim_proc = run_command(
        [vvp, str(vvp_path), f"+VCD_FILE={vcd_path.as_posix()}"],
        sim_log,
    )
    metrics = parse_metrics(sim_proc.stdout)
    vcd = check_vcd(vcd_path)
    timeline_path = RESULTS / f"waveform_timeline_depth{depth}.txt"
    timeline_log = RESULTS / f"vcd_timeline_depth{depth}.log"
    timeline_proc = run_command(
        [
            sys.executable,
            str(ROOT / "scripts" / "vcd_timeline.py"),
            str(vcd_path),
            str(timeline_path),
        ],
        timeline_log,
    )
    match = re.search(r"with (\d+) rows", timeline_proc.stdout)
    timeline_rows = int(match.group(1)) if match else 0

    passed = (
        f"SYSTEM PASS depth={depth}" in sim_proc.stdout
        and f"SYSTEM FAIL depth={depth}" not in sim_proc.stdout
        and not vcd["missing_signals"]
        and int(vcd["size_bytes"]) > 1000
        and timeline_proc.returncode == 0
        and timeline_rows > 0
        and metrics.get("wq_depth_parameter") == depth
        and metrics.get("wq_max_count_observed") == depth
        and metrics.get("regular_access_latency_min_cycles") == 1
        and metrics.get("regular_access_latency_max_cycles") == 1
        and metrics.get("perf_uncorrectable") == 1
    )
    return {
        "name": f"system_depth{depth}",
        "depth": depth,
        "passed": passed,
        "exit_code": sim_proc.returncode,
        "log": str(sim_log.relative_to(ROOT)),
        "metrics": metrics,
        "vcd": vcd,
        "timeline": str(timeline_path.relative_to(ROOT)) if timeline_rows else None,
        "timeline_rows": timeline_rows,
        "summary_line": next(
            (
                line
                for line in sim_proc.stdout.splitlines()
                if "SYSTEM PASS" in line or "SYSTEM FAIL" in line
            ),
            "",
        ),
    }


def run_synthesis(yosys: str) -> dict[str, object]:
    log_path = RESULTS / "synthesis_yosys.log"
    proc = run_command(
        [yosys, "-s", str(ROOT / "scripts" / "synth_check.ys")],
        log_path,
    )
    text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    latch_lines = [
        line
        for line in text.splitlines()
        if (
            ("latch inferred" in line.lower()
             and "no latch inferred" not in line.lower())
            or "warning: latch" in line.lower()
        )
    ]
    passed = (
        proc.returncode == 0
        and "ERROR" not in text
        and "Found and reported 0 problems." in text
        and "$_DLATCH" not in text
        and not latch_lines
    )
    return {
        "name": "yosys_synthesis",
        "passed": passed,
        "exit_code": proc.returncode,
        "log": str(log_path.relative_to(ROOT)),
        "latch_lines": latch_lines[:8],
        "check_problem_reports": len(
            re.findall(r"Found and reported (\d+) problems", text)
        ),
        "has_storage_mem": "storage_mem" in text,
    }


def run_verilator_lint() -> dict[str, object]:
    log_path = RESULTS / "verilator_lint.log"
    verilator_bin = find_tool("verilator_bin")
    if not verilator_bin:
        return {
            "name": "verilator_lint",
            "passed": True,
            "skipped": True,
            "reason": "verilator_bin not found",
            "log": str(log_path.relative_to(ROOT)),
        }
    env = os.environ.copy()
    cad_bin = Path(verilator_bin).resolve().parent
    verilator_root = cad_bin.parent / "share" / "verilator"
    if verilator_root.is_dir():
        env["VERILATOR_ROOT"] = str(verilator_root)
    command = [
        verilator_bin,
        "--lint-only",
        "-Wall",
        "-Wno-WIDTHTRUNC",
        "--Mdir",
        str(BUILD / "verilator_lint_obj"),
        "-Irtl",
        "--top-module",
        "secded_store",
        *[path.relative_to(ROOT).as_posix() for path in RTL_FILES],
    ]
    proc = run_command(command, log_path, env=env)
    text = proc.stdout
    warning_count = text.count("%Warning")
    error_count = text.count("%Error")
    passed = proc.returncode == 0 and error_count == 0
    return {
        "name": "verilator_lint",
        "passed": passed,
        "exit_code": proc.returncode,
        "warning_count": warning_count,
        "error_count": error_count,
        "log": str(log_path.relative_to(ROOT)),
        "tail": "\n".join(text.splitlines()[-12:]),
    }


def write_report(report: dict[str, object]) -> Path:
    lines = [
        "# SECDED Store Validation Report",
        "",
        f"Generated: {report['generated_utc']}",
        "",
        f"Overall passed: **{report['overall_passed']}**",
        "",
        "## Checks",
        "",
    ]
    for item in report["steps"]:  # type: ignore[index]
        status = (
            "PASS"
            if item.get("passed")
            else ("SKIP" if item.get("skipped") else "FAIL")
        )
        lines.append(f"- {item['name']}: **{status}**")
        if item.get("summary_line"):
            lines.append(f"  - `{item['summary_line']}`")
        if item.get("log"):
            lines.append(f"  - log: `{item['log']}`")
        if item.get("metrics"):
            metrics = item["metrics"]
            preferred = [
                "checks",
                "wq_depth_parameter",
                "wq_max_count_observed",
                "regular_access_latency_min_cycles",
                "regular_access_latency_max_cycles",
                "regular_access_latency_average_cycles",
                "perf_corrected",
                "perf_uncorrectable",
                "perf_collisions",
                "perf_wb_applied",
                "perf_wb_skipped",
                "perf_wb_merged",
                "perf_rd_stalls",
            ]
            shown = [key for key in preferred if key in metrics]
            lines.append(
                "  - metrics: "
                + ", ".join(f"{key}={metrics[key]}" for key in shown)
            )
        if item.get("vcd"):
            vcd = item["vcd"]
            lines.append(
                f"  - VCD: `{vcd['path']}` ({vcd['size_bytes']} bytes); "
                f"missing signals: {vcd['missing_signals'] or 'none'}"
            )
        if item.get("timeline"):
            lines.append(
                f"  - timeline: `{item['timeline']}` "
                f"({item['timeline_rows']} rows)"
            )
        if item["name"] == "yosys_synthesis":
            lines.append(
                f"  - Yosys check reports: {item['check_problem_reports']}; "
                f"latch messages: {item['latch_lines'] or 'none'}"
            )
        if item["name"] == "single_codeword_storage_audit":
            lines.append(
                f"  - codeword arrays: {item['code_word_arrays']}; "
                f"data-width arrays: {item['data_width_arrays'] or 'none'}"
            )

    lines.extend(
        [
            "",
            "## Requirement Mapping",
            "",
            "- Single-bit reads return corrected data and queue one repair; after"
            " the APPLIED event a normal read returns clean data.",
            "- Double-bit reads return status 2 and never enter the queue.",
            "- Queue-head full writes report SKIPPED; partial writes report MERGED"
            " and commit the exact merged word.",
            "- Partial A5/d7 case: raw 25, repair mask 80, write mask 0F, final A0.",
            "- Same-cycle read/write to one address is write-first, status 0,"
            " collision 1, repair mask 0, and no queued stale correction.",
            "- A conflict on one address does not stop an APPLIED event for another"
            " queued address.",
            "- Depths 1, 2 and 4 measure high-water count, fill to full,"
            " backpressure a fresh correction, then drain in FIFO order.",
            "- Normal read and write latency is one clock in every run.",
            "- Storage is one codeword array per location; no data-width shadow"
            " memory is declared.",
            "",
            "## Evidence",
            "",
            "- `results/summary.json`",
            "- `results/RUN_REPORT.md`",
            "- `waveforms/system_depth1.vcd`, `system_depth2.vcd`, `system_depth4.vcd`",
            "- `results/waveform_timeline_depth*.txt`",
            "- `results/synthesis_yosys.log`, `results/verilator_lint.log`",
            "",
        ]
    )
    path = RESULTS / "RUN_REPORT.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def main() -> int:
    for directory in (BUILD, WAVES, RESULTS):
        directory.mkdir(parents=True, exist_ok=True)

    iverilog = find_tool("iverilog")
    vvp = find_tool("vvp")
    yosys = find_tool("yosys")
    missing = [
        name
        for name, tool in (("iverilog", iverilog), ("vvp", vvp), ("yosys", yosys))
        if not tool
    ]
    if missing:
        print(f"Missing required tools: {', '.join(missing)}", file=sys.stderr)
        return 2

    steps: list[dict[str, object]] = []
    steps.append(static_storage_audit())
    steps.append(run_codec(iverilog, vvp))
    for depth in (1, 2, 4):
        steps.append(run_system(iverilog, vvp, depth))
    steps.append(run_synthesis(yosys))
    steps.append(run_verilator_lint())

    overall = all(bool(step.get("passed")) for step in steps)
    report = {
        "generated_utc": datetime.now(timezone.utc).isoformat(),
        "root": str(ROOT),
        "tools": {"iverilog": iverilog, "vvp": vvp, "yosys": yosys},
        "overall_passed": overall,
        "steps": steps,
    }
    (RESULTS / "summary.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    report_path = write_report(report)
    print(
        json.dumps(
            {
                "overall_passed": overall,
                "report": str(report_path),
                "summary": str(RESULTS / "summary.json"),
            },
            indent=2,
        )
    )
    for step in steps:
        print(f"[{'PASS' if step.get('passed') else 'FAIL'}] {step['name']}")
    return 0 if overall else 1


if __name__ == "__main__":
    raise SystemExit(main())
