#!/usr/bin/env python3
"""Extract read/event/memory-write records from the SECDED store VCD."""

from __future__ import annotations

import sys
from pathlib import Path


WANTED = {
    "rd_rsp_valid_o",
    "rd_rsp_addr_o",
    "rd_rsp_data_o",
    "rd_rsp_raw_data_o",
    "rd_rsp_status_o",
    "rd_rsp_repair_mask_o",
    "rd_rsp_error_pos_o",
    "rd_rsp_collision_o",
    "rd_rsp_write_mask_o",
    "wb_evt_valid_o",
    "wb_evt_addr_o",
    "wb_evt_data_o",
    "wb_evt_kind_o",
    "wb_evt_write_mask_o",
    "wq_count_o",
    "wq_high_water_o",
    "wq_full_o",
    "wq_head_valid_o",
    "wq_head_addr_o",
    "wq_head_data_o",
    "wq_head_state_o",
    "dbg_mem_wr_valid_o",
    "dbg_mem_wr_addr_o",
    "dbg_mem_wr_code_o",
    "dbg_mem_wr_source_o",
    "rd_req_valid_i",
    "rd_addr_i",
    "wr_req_valid_i",
    "wr_addr_i",
    "wr_data_i",
    "wr_mask_i",
}

READ_SIGNALS = {
    "rd_rsp_valid_o",
    "rd_rsp_addr_o",
    "rd_rsp_data_o",
    "rd_rsp_raw_data_o",
    "rd_rsp_status_o",
    "rd_rsp_repair_mask_o",
    "rd_rsp_error_pos_o",
    "rd_rsp_collision_o",
    "rd_rsp_write_mask_o",
}

EVENT_SIGNALS = {
    "wb_evt_valid_o",
    "wb_evt_addr_o",
    "wb_evt_data_o",
    "wb_evt_kind_o",
    "wb_evt_write_mask_o",
}

MEMWR_SIGNALS = {
    "dbg_mem_wr_valid_o",
    "dbg_mem_wr_addr_o",
    "dbg_mem_wr_code_o",
    "dbg_mem_wr_source_o",
}


def format_value(value: str) -> str:
    if value in ("0", "1"):
        return value
    if any(ch in value for ch in "xXzZ"):
        return value
    width = len(value)
    hex_width = max(1, (width + 3) // 4)
    try:
        return f"0x{int(value, 2):0{hex_width}X}"
    except ValueError:
        return value


def parse_vcd(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    scope: list[str] = []
    id_to_name: dict[str, str] = {}
    in_header = True
    current_time = 0
    groups: dict[int, list[tuple[str, str]]] = {}

    for line in lines:
        stripped = line.strip()
        if stripped == "$enddefinitions $end":
            in_header = False
            continue
        if in_header:
            if stripped.startswith("$scope"):
                parts = stripped.split()
                if len(parts) >= 3:
                    scope.append(parts[2])
            elif stripped == "$upscope $end":
                if scope:
                    scope.pop()
            elif stripped.startswith("$var") and scope == ["tb_secded_store"]:
                parts = stripped.split()
                if len(parts) >= 5:
                    var_id = parts[3]
                    name = parts[4]
                    if name in WANTED:
                        id_to_name[var_id] = name
            continue

        if stripped.startswith("#"):
            try:
                current_time = int(stripped[1:])
            except ValueError:
                pass
            groups.setdefault(current_time, [])
            continue
        if not stripped:
            continue
        if stripped.startswith("b"):
            parts = stripped.split()
            if len(parts) >= 2:
                bits = parts[0][1:]
                var_id = parts[1]
                groups.setdefault(current_time, []).append((var_id, bits))
        else:
            token = stripped.split()[0]
            if len(token) >= 2 and token[0] in "01xXzZ":
                value = token[0]
                var_id = token[1:]
                groups.setdefault(current_time, []).append((var_id, value))

    state: dict[str, str] = {name: "x" for name in WANTED}
    records: list[tuple[int, str]] = []

    for timestamp in sorted(groups):
        changed_names: set[str] = set()
        for var_id, value in groups[timestamp]:
            name = id_to_name.get(var_id)
            if name is not None:
                state[name] = value
                changed_names.add(name)

        t_ns = timestamp / 1000.0
        if state.get("rd_rsp_valid_o") == "1" and (changed_names & READ_SIGNALS):
            records.append((timestamp, (
                f"READ  t={t_ns:g}ns "
                f"addr={format_value(state['rd_rsp_addr_o'])} "
                f"data={format_value(state['rd_rsp_data_o'])} "
                f"raw={format_value(state['rd_rsp_raw_data_o'])} "
                f"status={format_value(state['rd_rsp_status_o'])} "
                f"repair_mask={format_value(state['rd_rsp_repair_mask_o'])} "
                f"pos={format_value(state['rd_rsp_error_pos_o'])} "
                f"collision={state['rd_rsp_collision_o']} "
                f"write_mask={format_value(state['rd_rsp_write_mask_o'])} "
                f"queue={format_value(state['wq_count_o'])}"
            )))
        if state.get("wb_evt_valid_o") == "1" and (changed_names & EVENT_SIGNALS):
            records.append((timestamp, (
                f"EVENT t={t_ns:g}ns "
                f"addr={format_value(state['wb_evt_addr_o'])} "
                f"kind={format_value(state['wb_evt_kind_o'])} "
                f"data={format_value(state['wb_evt_data_o'])} "
                f"write_mask={format_value(state['wb_evt_write_mask_o'])} "
                f"queue={format_value(state['wq_count_o'])}"
            )))
        if state.get("dbg_mem_wr_valid_o") == "1" and (changed_names & MEMWR_SIGNALS):
            records.append((timestamp, (
                f"MEMWR t={t_ns:g}ns "
                f"source={format_value(state['dbg_mem_wr_source_o'])} "
                f"addr={format_value(state['dbg_mem_wr_addr_o'])} "
                f"code={format_value(state['dbg_mem_wr_code_o'])}"
            )))

    records.sort(key=lambda item: (item[0], item[1]))
    return [text for _, text in records]


def main() -> int:
    if len(sys.argv) != 3:
        print("usage: vcd_timeline.py <input.vcd> <output.txt>", file=sys.stderr)
        return 2
    input_path = Path(sys.argv[1])
    output_path = Path(sys.argv[2])
    rows = parse_vcd(input_path)
    output_path.write_text(
        f"# Transaction timeline extracted from {input_path.name}\n"
        f"# {len(rows)} read-response/event/memory-write rows\n\n"
        + "\n".join(rows) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {output_path} with {len(rows)} rows")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
