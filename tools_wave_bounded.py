"""Render Amaranth VCD dumps of BoundedMonitor tests as ASCII waveform tables.

Each table aligns, per clock cycle, the accepted events (edge detector outputs),
the recorded bounded state, the bus activity and the interrupt output, so the
acceptance-to-interrupt behavior of every source can be compared directly.
"""
import sys
from pathlib import Path


def parse_vcd(path):
    identifiers = {}
    width = {}
    values = {}
    current_time = 0
    in_header = True

    for raw_line in Path(path).read_text().splitlines():
        line = raw_line.strip()
        if line == "$enddefinitions $end":
            in_header = False
            continue
        if in_header:
            if line.startswith("$var"):
                parts = line.split()
                # $var wire <width> <id> <name> $end
                width[parts[3]] = int(parts[2])
                identifiers[parts[3]] = parts[4]
            continue
        if line.startswith("#"):
            current_time = int(line[1:])
            continue
        if not line:
            continue
        if line[0] == "b":
            value, _, ident = line.partition(" ")
            values.setdefault(ident, []).append((current_time, int(value[1:], 2)))
        elif line[0] in "01xz":
            ident = line[1:]
            values.setdefault(ident, []).append((current_time, int(line[0])))

    name_to_id = {name: ident for ident, name in identifiers.items()}
    return name_to_id, width, values


def value_at(transitions, time, width):
    result = 0
    for stamp, value in transitions:
        if stamp <= time:
            result = value
        else:
            break
    if width == 1:
        return str(result)
    return f"{result:0{width}b}"


def render(path, signals, period_fs=1_000_000_000):
    name_to_id, widths, values = parse_vcd(path)
    last_time = max(stamp for trans in values.values() for stamp, _ in trans)
    # Sample just before each rising clock edge, i.e. at cycle end (time = n*period).
    cycles = last_time // period_fs

    rows = []
    for label, vcd_name, kind in signals:
        ident = name_to_id[vcd_name]
        width = widths[ident]
        samples = [
            value_at(values[ident], cycle * period_fs, width)
            for cycle in range(cycles + 1)
        ]
        rows.append((label, samples, kind))

    header = "cycle | " + " | ".join(f"{cycle:^5}" for cycle in range(cycles + 1))
    sep = "-" * len(header)
    lines = [f"VCD: {path}", header, sep]
    for label, samples, kind in rows:
        if kind == "bus":
            body = " | ".join(f"{sample:^5}" for sample in samples)
        else:
            body = " | ".join(f"{sample:^5}" for sample in samples)
        lines.append(f"{label:<11}| {body}")
    lines.append(sep)
    return "\n".join(lines)


SIGNALS = [
    # (row label, VCD name, kind)
    ("e0.i",      "edge_0__i",   "bit"),
    ("e0.trg",    "edge_0__trg", "bit"),
    ("e0.count",  "count_0",     "bus"),
    ("e0.sat",    "sat_0",       "bit"),
    ("e1.i",      "edge_1__i",   "bit"),
    ("e1.trg",    "edge_1__trg", "bit"),
    ("e1.count",  "count_1",     "bus"),
    ("e1.sat",    "sat_1",       "bit"),
    ("lvl.i",     "level__i",    "bit"),
    ("lvl.pend",  "flag_2",      "bit"),
    ("enable",    "enable",      "bus"),
    ("pending",   "pending",     "bus"),
    ("saturated", "saturated",   "bus"),
    ("r_stb",     "r_stb",       "bit"),
    ("w_stb",     "w_stb",       "bit"),
    ("addr",      "addr",        "bus"),
    ("w_data",    "w_data",      "bus"),
    ("r_data",    "r_data",      "bus"),
    ("irq src.i", "src__i",      "bit"),
]


def main():
    vcds = [
        "test_event_bounded_backlog.vcd",
        "test_event_bounded_saturation.vcd",
        "test_event_bounded_mask.vcd",
        "test_event_bounded_bus.vcd",
    ]
    out_path = Path("build/waveforms.txt")
    blocks = []
    for vcd in vcds:
        if Path(vcd).exists():
            blocks.append(render(vcd, SIGNALS))
    out_path.write_text("\n\n".join(blocks) + "\n")
    print(f"wrote {out_path} ({len(blocks)} waveform tables)")


if __name__ == "__main__":
    sys.exit(main())
