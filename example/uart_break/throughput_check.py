from wave_check import analyze_waveform, changes_for, parse_vcd


EXPECTED_CLOCK_PERIOD = 20
EXPECTED_BIT_TIME = 20
EXPECTED_FRAME_TIME = 200


def check_throughput(new_vcd_path, original_vcd_path):
    new_result = analyze_waveform(str(new_vcd_path), "uart_break")
    new_frames = new_result["frames"][:2]
    new_start_gap = (
        new_frames[1]["start"] - new_frames[0]["start"] if len(new_frames) >= 2 else None
    )

    original_data = parse_vcd(str(original_vcd_path))
    clock_changes = changes_for(original_data, "tx_clk")
    rising_times = [time for time, value in clock_changes if value == 1]
    clock_periods = [
        current - previous
        for previous, current in zip(rising_times, rising_times[1:])
    ]
    non_constant_periods = sorted({period for period in clock_periods if period != EXPECTED_CLOCK_PERIOD})

    original_state_changes = changes_for(original_data, "state")
    original_frame_starts = [
        time for time, value in original_state_changes if value == "DATA"
    ]
    original_tx_changes = changes_for(original_data, "tx_bit")
    original_pin_falling_times = [
        time
        for time, value in original_tx_changes
        if value == 0 and time >= 300 and time <= 1400
    ]

    errors = []
    if new_start_gap != EXPECTED_FRAME_TIME:
        errors.append(f"new back-to-back start gap {new_start_gap} != {EXPECTED_FRAME_TIME}")
    if non_constant_periods:
        errors.append(f"original uart_tx clock periods contain {non_constant_periods}")
    expected_original_starts = [330, 670, 1010, 1350]
    if original_frame_starts != expected_original_starts:
        errors.append(
            f"original uart_tx frame starts {original_frame_starts} != {expected_original_starts}"
        )

    return {
        "errors": errors,
        "new_first_bytes": [(frame["start"], frame["byte"]) for frame in new_frames],
        "new_back_to_back_start_gap": new_start_gap,
        "expected_frame_time": EXPECTED_FRAME_TIME,
        "original_clock_period_samples": len(clock_periods),
        "original_clock_period": EXPECTED_CLOCK_PERIOD,
        "original_frame_starts": original_frame_starts,
        "original_pin_falling_times": original_pin_falling_times,
        "timing_model": "one clock cycle per UART bit; ten cycles per 8N1 frame",
        "matches_existing_timing": not errors,
    }
