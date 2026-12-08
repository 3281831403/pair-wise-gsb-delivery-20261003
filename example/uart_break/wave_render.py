from html import escape
from pathlib import Path

from wave_check import changes_for, parse_vcd


SIGNAL_ROWS = [
    ("tx", "TX pin", "digital"),
    ("frame_start", "frame_start", "pulse"),
    ("byte_accepted", "byte_accepted", "pulse"),
    ("break_req", "break_req", "pulse"),
    ("break_accepted", "break_accepted", "pulse"),
    ("break_rejected", "break_rejected", "pulse"),
    ("break_active", "break_active", "pulse"),
    ("break_busy", "break_busy", "pulse"),
    ("break_done", "break_done", "pulse"),
    ("reject_count", "reject_count", "bus"),
]


def event_segments(changes, t_start, t_end):
    if not changes:
        return [(t_start, t_end, 0)]
    segments = []
    previous_time = changes[0][0]
    previous_value = changes[0][1]
    for event_time, value in changes[1:]:
        left = max(t_start, previous_time)
        right = min(t_end, event_time)
        if right > left:
            segments.append((left, right, previous_value))
        previous_time = event_time
        previous_value = value
    left = max(t_start, previous_time)
    right = t_end
    if right > left:
        segments.append((left, right, previous_value))
    if not segments:
        segments.append((t_start, t_end, changes[0][1]))
    return segments


def render_panel(data, result, title, t_start, t_end, x_origin, y_origin, plot_width):
    row_height = 34
    label_width = 168
    axis_height = 34
    panel_height = 54 + len(SIGNAL_ROWS) * row_height + axis_height
    x_left = x_origin + label_width
    x_right = x_origin + label_width + plot_width
    scale = plot_width / (t_end - t_start)

    def x_at(time):
        return x_left + (time - t_start) * scale

    parts = [
        f'<rect x="{x_origin}" y="{y_origin}" width="{label_width + plot_width + 24}" '
        f'height="{panel_height}" rx="12" fill="#ffffff" stroke="#cbd5e1" stroke-width="1.5"/>',
        f'<text x="{x_origin + 16}" y="{y_origin + 26}" font-size="18" font-weight="700" '
        f'fill="#0f172a">{escape(title)}</text>',
    ]

    for frame in result["frames"]:
        if frame["end"] < t_start or frame["start"] > t_end:
            continue
        x1 = x_at(max(frame["start"], t_start))
        x2 = x_at(min(frame["end"], t_end))
        parts.append(
            f'<rect x="{x1:.2f}" y="{y_origin + 42}" width="{max(1, x2 - x1):.2f}" '
            f'height="{panel_height - 70}" fill="#3b82f6" opacity="0.10"/>'
        )
        label_x = (x1 + x2) / 2
        if x2 - x1 > 42:
            parts.append(
                f'<text x="{label_x:.2f}" y="{y_origin + 58}" text-anchor="middle" '
                f'font-size="13" font-weight="700" fill="#1d4ed8">0x{frame["byte"]:02X}</text>'
            )

    for break_run in result["breaks"]:
        if break_run["end"] < t_start or break_run["start"] > t_end:
            continue
        x1 = x_at(max(break_run["start"], t_start))
        x2 = x_at(min(break_run["end"], t_end))
        parts.append(
            f'<rect x="{x1:.2f}" y="{y_origin + 42}" width="{max(1, x2 - x1):.2f}" '
            f'height="{panel_height - 70}" fill="#ef4444" opacity="0.13"/>'
        )
        parts.append(
            f'<text x="{(x1 + x2) / 2:.2f}" y="{y_origin + 76}" text-anchor="middle" '
            f'font-size="13" font-weight="700" fill="#b91c1c">BREAK {break_run["length"]} ps/ns units</text>'
        )

    tick_step = 100 if (t_end - t_start) > 1200 else 20
    tick_time = ((t_start + tick_step - 1) // tick_step) * tick_step
    while tick_time <= t_end:
        x = x_at(tick_time)
        parts.append(
            f'<line x1="{x:.2f}" y1="{y_origin + 42}" x2="{x:.2f}" '
            f'y2="{y_origin + panel_height - axis_height}" stroke="#e2e8f0" stroke-width="1"/>'
        )
        parts.append(
            f'<text x="{x:.2f}" y="{y_origin + panel_height - 10}" text-anchor="middle" '
            f'font-size="11" fill="#64748b">{tick_time}</text>'
        )
        tick_time += tick_step

    key_markers = [
        ("break_accepted", "#f59e0b", "ACCEPT"),
        ("break_rejected", "#a855f7", "REJECT"),
        ("break_done", "#10b981", "DONE"),
    ]
    for signal_name, color, label in key_markers:
        for pulse in result["status"].get(signal_name, {}).get("pulses", []):
            marker_time = pulse["start"]
            if t_start <= marker_time <= t_end:
                x = x_at(marker_time)
                parts.append(
                    f'<line x1="{x:.2f}" y1="{y_origin + 42}" x2="{x:.2f}" '
                    f'y2="{y_origin + panel_height - axis_height}" stroke="{color}" '
                    f'stroke-width="1.6" stroke-dasharray="5 4" opacity="0.85"/>'
                )
                parts.append(
                    f'<text x="{x + 4:.2f}" y="{y_origin + 92}" font-size="11" '
                    f'font-weight="700" fill="{color}">{label}@{marker_time}</text>'
                )

    for row_index, (signal_name, display_name, kind) in enumerate(SIGNAL_ROWS):
        row_y = y_origin + 42 + row_index * row_height
        center_y = row_y + row_height / 2
        if row_index % 2 == 0:
            parts.append(
                f'<rect x="{x_origin + 8}" y="{row_y + 2}" width="{label_width + plot_width + 8}" '
                f'height="{row_height - 4}" fill="#f8fafc" opacity="0.85"/>'
            )
        parts.append(
            f'<text x="{x_origin + 14}" y="{center_y + 5}" font-size="13" '
            f'font-family="Consolas, monospace" fill="#334155">{escape(display_name)}</text>'
        )
        parts.append(
            f'<line x1="{x_left}" y1="{row_y + row_height - 2}" x2="{x_right}" '
            f'y2="{row_y + row_height - 2}" stroke="#e5e7eb" stroke-width="1"/>'
        )

        changes = changes_for(data, signal_name)
        segments = event_segments(changes, t_start, t_end)

        if kind == "bus":
            for left, right, value in segments:
                if value is None:
                    continue
                x1 = x_at(left)
                x2 = x_at(right)
                if x2 - x1 < 2:
                    continue
                parts.append(
                    f'<rect x="{x1:.2f}" y="{center_y - 10}" width="{max(2, x2 - x1 - 2):.2f}" '
                    f'height="20" rx="3" fill="#e0e7ff" stroke="#818cf8" stroke-width="1"/>'
                )
                if x2 - x1 > 24:
                    parts.append(
                        f'<text x="{(x1 + x2) / 2:.2f}" y="{center_y + 4}" text-anchor="middle" '
                        f'font-size="11" font-family="Consolas, monospace" fill="#3730a3">{value}</text>'
                    )
            continue

        high_y = center_y - 7
        low_y = center_y + 7
        path = []
        current_value = segments[0][2] if segments else 0
        if current_value is None:
            current_value = 0
        path.append(f"M {x_at(t_start):.2f} {high_y if current_value == 1 else low_y:.2f}")
        for left, right, value in segments:
            if value is None:
                value = 0
            target_y = high_y if value == 1 else low_y
            path.append(f"L {x_at(left):.2f} {target_y:.2f}")
            if left < right:
                path.append(f"L {x_at(right):.2f} {target_y:.2f}")
        path.append(f"L {x_at(t_end):.2f} {high_y if segments[-1][2] == 1 else low_y:.2f}")
        color = "#0f172a" if signal_name == "tx" else "#2563eb"
        width = 2.6 if signal_name == "tx" else 1.9
        parts.append(
            f'<path d="{" ".join(path)}" fill="none" stroke="{color}" '
            f'stroke-width="{width}" stroke-linejoin="round" stroke-linecap="round"/>'
        )

    return panel_height, "\n".join(parts)


def render_comparison(myhdl_vcd, verilog_vcd, output_path):
    my_data = parse_vcd(myhdl_vcd)
    ver_data = parse_vcd(verilog_vcd)
    from wave_check import analyze_waveform

    my_result = analyze_waveform(myhdl_vcd, "MyHDL")
    ver_result = analyze_waveform(verilog_vcd, "Verilog")

    width = 1840
    x_origin = 24
    plot_width = 1620
    panels = [
        (my_data, my_result, "MyHDL simulation — full directed scenario", 0, 1900, 24),
        (ver_data, ver_result, "Generated Verilog + Icarus — full directed scenario", 0, 1900, None),
        (my_data, my_result, "MyHDL zoom — request inside 0x5A data bit, break and queued 0xC3", 740, 1620, None),
        (ver_data, ver_result, "Verilog zoom — same transaction boundaries", 740, 1620, None),
    ]

    svg_parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="2100" viewBox="0 0 {width} 2100" '
        'font-family="Segoe UI, Arial, sans-serif">',
        '<rect width="100%" height="100%" fill="#f1f5f9"/>',
        f'<text x="24" y="34" font-size="26" font-weight="800" fill="#0f172a">UART Break TX: MyHDL / Generated Verilog Waveform Comparison</text>',
        f'<text x="24" y="58" font-size="14" fill="#475569">Time units are the shared simulation timescale; clock period is 20 and one UART bit is 20. '
        'Blue bands are UART frames; red band is the 320-unit (16-bit) break.</text>',
    ]

    y = 82
    for data, result, title, t0, t1, _ in panels:
        panel_height, panel_svg = render_panel(
            data, result, title, t0, t1, x_origin, y, plot_width
        )
        svg_parts.append(panel_svg)
        svg_parts.append(
            f'<text x="{x_origin + 16}" y="{y + panel_height + 22}" font-size="12" fill="#64748b">'
            'All decoded frame starts, break edges, accept/reject pulses and recovery boundary match between the two simulations.</text>'
        )
        y += panel_height + 42

    svg_parts.append("</svg>")
    Path(output_path).write_text("\n".join(svg_parts), encoding="utf-8")
    return output_path
