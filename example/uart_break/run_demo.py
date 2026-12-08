import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
BUILD = HERE / "build"
WORKSPACE_ROOT = HERE.parents[1]

MYHDL_VCD = BUILD / "myhdl_uart_break.vcd"
VERILOG_VCD = BUILD / "verilog_uart_break.vcd"
VERILOG_RTL = BUILD / "uart_break_tx.v"
VERILOG_TB = HERE / "tb_uart_break_demo.v"
VERILOG_VVP = BUILD / "verilog_demo.vvp"
SYNTH_RTL = BUILD / "uart_break_synth.v"
SYNTH_LOG = BUILD / "synthesis.log"
SVG_PATH = BUILD / "waveform_comparison.svg"
REPORT_JSON = BUILD / "comparison_report.json"
REPORT_MD = BUILD / "comparison_report.md"


def tool_path(name):
    found = shutil.which(name)
    if found:
        return found
    env_file = WORKSPACE_ROOT / ".gsb-environment.json"
    tool_root = json.loads(env_file.read_text(encoding="utf-8"))["toolchain_root"]
    suffix = ".exe" if os.name == "nt" else ""
    candidate = Path(tool_root) / "cad" / "oss-cad-suite" / "bin" / f"{name}{suffix}"
    if candidate.exists():
        return str(candidate)
    raise FileNotFoundError(f"required tool not found: {name}")


def run_command(command, cwd=None):
    printable = " ".join(str(part) for part in command)
    print(f"\n+ {printable}")
    result = subprocess.run(
        [str(part) for part in command],
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        env=os.environ.copy(),
    )
    if result.stdout:
        print(result.stdout)
    if result.stderr:
        print(result.stderr)
    if result.returncode != 0:
        raise RuntimeError(f"command failed ({result.returncode}): {printable}")
    return result


def key_timeline(result):
    return {
        "frames": [(frame["start"], frame["byte"]) for frame in result["frames"]],
        "breaks": [
            (break_run["start"], break_run["end"], break_run["length"])
            for break_run in result["breaks"]
        ],
        "frame_start": [
            (pulse["start"], pulse["end"]) for pulse in result["frame_start_pulses"]
        ],
        "break_req": [
            (pulse["start"], pulse["end"]) for pulse in result["break_req_pulses"]
        ],
        "break_accepted": [
            (pulse["start"], pulse["end"])
            for pulse in result["status"]["break_accepted"]["pulses"]
        ],
        "break_rejected": [
            (pulse["start"], pulse["end"])
            for pulse in result["status"]["break_rejected"]["pulses"]
        ],
        "break_done": [
            (pulse["start"], pulse["end"])
            for pulse in result["status"]["break_done"]["pulses"]
        ],
        "reject_count_final": result["reject_count_changes"][-1][1]
        if result["reject_count_changes"]
        else None,
        "break_accept_cycle": result["break_accept_cycle_changes"][-1][1]
        if result["break_accept_cycle_changes"]
        else None,
    }


def compare_timelines(myhdl_timeline, verilog_timeline):
    mismatches = []
    for key in myhdl_timeline:
        if myhdl_timeline[key] != verilog_timeline.get(key):
            mismatches.append(
                {
                    "signal_or_event": key,
                    "myhdl": myhdl_timeline[key],
                    "verilog": verilog_timeline.get(key),
                }
            )
    return mismatches


def run_synthesis(iverilog_dir):
    yosys = tool_path("yosys")
    command = [
        yosys,
        "-p",
        f"read_verilog -sv {VERILOG_RTL.as_posix()}; "
        f"synth -top uart_break_tx; stat; "
        f"write_verilog -noattr {SYNTH_RTL.as_posix()}",
    ]
    result = run_command(command)
    SYNTH_LOG.write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
    synth_text = SYNTH_RTL.read_text(encoding="utf-8", errors="replace")
    log_text = SYNTH_LOG.read_text(encoding="utf-8", errors="replace")
    dff_cells = 0
    latch_cells = 0
    final_stat_section = log_text.split("Printing statistics.")[-1]
    for line in final_stat_section.splitlines():
        stripped = line.strip()
        if "$_DFF" in stripped and stripped.startswith(tuple("0123456789")):
            try:
                dff_cells += int(stripped.split()[0])
            except ValueError:
                pass
        if "$_DLATCH" in stripped and stripped.startswith(tuple("0123456789")):
            try:
                latch_cells += int(stripped.split()[0])
            except ValueError:
                pass
    latch_in_netlist = "$_DLATCH" in synth_text or "DLATCH" in synth_text
    problems = "Found and reported 0 problems" in log_text
    return {
        "returncode": 0,
        "yosys_log": str(SYNTH_LOG),
        "synth_netlist": str(SYNTH_RTL),
        "flip_flop_cells": dff_cells,
        "latch_cells_in_stat": latch_cells,
        "latch_cell_in_netlist": latch_in_netlist,
        "check_zero_problems": problems,
        "no_unexpected_latches": (not latch_in_netlist and latch_cells == 0 and problems),
    }


def static_resource_check():
    rtl = (HERE / "uart_break_tx.py").read_text(encoding="utf-8")
    forbidden = ["Queue(", "FIFO(", "fifo_", "byte_queue", "memory", "mem["]
    found_forbidden = [token for token in forbidden if token in rtl]
    byte_registers = rtl.count("Signal(intbv(0)[8:])")
    return {
        "forbidden_queue_or_memory_tokens": found_forbidden,
        "eight_bit_byte_register_declarations": byte_registers,
        "at_most_one_pending_byte_register": byte_registers == 2,
        "no_byte_string_storage": not found_forbidden and byte_registers == 2,
    }


def write_markdown_report(report):
    my = report["myhdl_check"]
    vl = report["verilog_check"]
    synthesis = report["synthesis"]
    resources = report["resources"]
    timeline = report["timeline_comparison"]

    lines = [
        "# UART Break TX 验证报告",
        "",
        "## 结论",
        "",
        f"- MyHDL 协议检查：{'通过' if not my['errors'] else '失败'}",
        f"- 生成 Verilog/Icarus 协议检查：{'通过' if not vl['errors'] else '失败'}",
        f"- MyHDL 与 Verilog 关键时间线对照：{'完全一致' if not timeline['mismatches'] else '存在差异'}",
        f"- Yosys 综合意外锁存器：{'未发现' if synthesis['no_unexpected_latches'] else '发现异常'}",
        f"- 触发器单元数：{synthesis['flip_flop_cells']}；锁存器单元数：{synthesis['latch_cells_in_stat']}",
        f"- 字节存储：`shift_byte` + 单个 `hold_byte`，共 {resources['eight_bit_byte_register_declarations']} 个 8 位寄存器；无 FIFO/字节数组。",
    ]
    throughput = report.get("throughput")
    if throughput:
        lines.extend(
            [
                "",
                "## 吞吐时序对照",
                "",
                f"- 新模块无特殊请求时前两帧起始间隔：{throughput['new_back_to_back_start_gap']} 个时间单位（期望 {throughput['expected_frame_time']}）。",
                f"- 原 `example/uart_tx/uart_tx.py` 时钟周期：{throughput['original_clock_period']} 个时间单位，每个 UART 比特占一个时钟周期。",
                f"- 原示例四个帧的 `DATA` 状态/起始边界：{throughput['original_frame_starts']}",
                f"- 时序模型：{throughput['timing_model']}；对照结果：{'一致' if throughput['matches_existing_timing'] else '不一致'}。",
            ]
        )
    lines.extend(
        [
            "",
            "## 场景事件",
            "",
            "| 事件 | 时间（共享时间单位） |",
            "| --- | ---: |",
        ]
    )
    mt = report["myhdl_timeline"]
    for index, (start, byte_value) in enumerate(mt["frames"]):
        lines.append(f"| UART 帧 {index + 1}: `0x{byte_value:02X}` 起始 | {start} |")
    if mt["breaks"]:
        start, end, length = mt["breaks"][0]
        lines.append(f"| Break 低电平 | {start} → {end}，长度 {length} |")
    for name, label in (
        ("break_accepted", "Break 请求实际接受脉冲"),
        ("break_rejected", "第二次 Break 请求拒绝脉冲"),
        ("break_done", "Break 结束/恢复脉冲"),
    ):
        pulses = mt[name]
        if pulses:
            lines.append(f"| {label} | {pulses[0][0]} → {pulses[0][1]} |")
    lines.extend(
        [
            f"| `break_accept_cycle` | {mt['break_accept_cycle']} |",
            f"| `reject_count` 终值 | {mt['reject_count_final']} |",
            "",
            "## 交付文件",
            "",
            "- RTL/MyHDL：`example/uart_break/uart_break_tx.py`",
            "- MyHDL 场景：`example/uart_break/run_myhdl.py`",
            "- Verilog testbench：`example/uart_break/tb_uart_break_demo.v`",
            "- 生成 Verilog：`example/uart_break/build/uart_break_tx.v`",
            "- MyHDL VCD：`example/uart_break/build/myhdl_uart_break.vcd`",
            "- Verilog VCD：`example/uart_break/build/verilog_uart_break.vcd`",
            "- 波形对照 SVG：`example/uart_break/build/waveform_comparison.svg`",
            "- 综合网表/日志：`example/uart_break/build/uart_break_synth.v`、`example/uart_break/build/synthesis.log`",
            "",
            "## 复现命令",
            "",
            "```powershell",
            r".\.venv\Scripts\python.exe example\uart_break\run_demo.py",
            "```",
            "",
        ]
    )
    if my["errors"] or vl["errors"] or timeline["mismatches"]:
        lines.extend(["## 检查错误", ""])
        lines.extend(f"- MyHDL: {error}" for error in my["errors"])
        lines.extend(f"- Verilog: {error}" for error in vl["errors"])
        lines.extend(f"- 对照差异: {mismatch}" for mismatch in timeline["mismatches"])
    REPORT_MD.write_text("\n".join(lines), encoding="utf-8")


def main():
    BUILD.mkdir(parents=True, exist_ok=True)
    tool_bin = str(Path(tool_path("iverilog")).parent)
    os.environ["PATH"] = tool_bin + os.pathsep + os.environ.get("PATH", "")

    run_command([sys.executable, str(HERE / "run_myhdl.py")], cwd=HERE)
    run_command([sys.executable, str(HERE / "build_verilog.py")], cwd=HERE)
    run_command(
        [
            tool_path("iverilog"),
            "-g2012",
            "-Wall",
            "-o",
            VERILOG_VVP,
            VERILOG_RTL,
            VERILOG_TB,
        ]
    )
    run_command([tool_path("vvp"), VERILOG_VVP], cwd=BUILD)

    sys.path.insert(0, str(HERE))
    from wave_check import analyze_waveform, check_scenario
    from wave_render import render_comparison
    from throughput_check import check_throughput

    original_uart_script = HERE.parent / "uart_tx" / "uart_tx.py"
    original_reference_vcd = BUILD / "original_uart_tx_tb.vcd"
    run_command([sys.executable, str(original_uart_script)], cwd=original_uart_script.parent)
    shutil.copy2(original_uart_script.parent / "tb.vcd", original_reference_vcd)
    throughput = check_throughput(MYHDL_VCD, original_reference_vcd)

    my_result = analyze_waveform(MYHDL_VCD, "MyHDL")
    ver_result = analyze_waveform(VERILOG_VCD, "Generated Verilog")
    my_errors = check_scenario(my_result)
    ver_errors = check_scenario(ver_result)
    my_timeline = key_timeline(my_result)
    ver_timeline = key_timeline(ver_result)
    mismatches = compare_timelines(my_timeline, ver_timeline)

    render_comparison(MYHDL_VCD, VERILOG_VCD, SVG_PATH)
    synthesis = run_synthesis(tool_bin)
    resources = static_resource_check()

    report = {
        "myhdl_check": {"errors": my_errors, "timeline": my_timeline},
        "verilog_check": {"errors": ver_errors, "timeline": ver_timeline},
        "myhdl_timeline": my_timeline,
        "verilog_timeline": ver_timeline,
        "timeline_comparison": {"mismatches": mismatches},
        "synthesis": synthesis,
        "resources": resources,
        "throughput": throughput,
        "artifacts": {
            "myhdl_vcd": str(MYHDL_VCD),
            "verilog_vcd": str(VERILOG_VCD),
            "svg": str(SVG_PATH),
            "verilog_rtl": str(VERILOG_RTL),
        },
    }
    REPORT_JSON.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    write_markdown_report(report)

    published_artifacts = [
        (SVG_PATH, HERE / "waveform_comparison.svg"),
        (REPORT_MD, HERE / "VERIFICATION_REPORT.md"),
        (REPORT_JSON, HERE / "comparison_report.json"),
        (VERILOG_RTL, HERE / "uart_break_tx.generated.v"),
        (MYHDL_VCD, HERE / "myhdl_uart_break.vcd"),
        (VERILOG_VCD, HERE / "verilog_uart_break.vcd"),
        (BUILD / "verilog_events.log", HERE / "verilog_events.txt"),
    ]
    for source, destination in published_artifacts:
        shutil.copy2(source, destination)

    print("\n=== SUMMARY ===")
    print("MyHDL errors:", my_errors)
    print("Verilog errors:", ver_errors)
    print("Timeline mismatches:", mismatches)
    print("Synthesis latches OK:", synthesis["no_unexpected_latches"])
    print("Resource check:", resources)
    print("Throughput match:", throughput["matches_existing_timing"], throughput)
    print("Report:", REPORT_MD)
    print("SVG:", SVG_PATH)

    if (
        my_errors
        or ver_errors
        or mismatches
        or not synthesis["no_unexpected_latches"]
        or not resources["no_byte_string_storage"]
        or not throughput["matches_existing_timing"]
    ):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
