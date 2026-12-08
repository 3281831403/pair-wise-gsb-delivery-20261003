import json
from collections import defaultdict


BIT_TIME = 20
FRAME_BITS = 10
FRAME_TIME = BIT_TIME * FRAME_BITS
BREAK_BITS = 16
BREAK_TIME = BIT_TIME * BREAK_BITS


class VcdData:
    def __init__(self):
        self.signal_ids = {}
        self.id_name = {}
        self.changes = defaultdict(list)
        self.times = []
        self.time_scale = "1ns"


def parse_vcd(path):
    data = VcdData()
    scope = []
    time = 0
    in_definitions = True
    timescale_pending = False

    with open(path, "r", encoding="utf-8", errors="replace") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue

            if line.startswith("$enddefinitions"):
                in_definitions = False
                continue
            if in_definitions:
                if line.startswith("$timescale"):
                    if "$end" in line:
                        parts = line.split()
                        data.time_scale = parts[1] if len(parts) > 1 else "1ns"
                    else:
                        timescale_pending = True
                    continue
                if timescale_pending:
                    token = line.replace("$end", "").strip()
                    if token:
                        data.time_scale = token
                    timescale_pending = False
                    continue
                if line.startswith("$scope"):
                    parts = line.split()
                    scope.append(parts[2])
                elif line.startswith("$upscope"):
                    if scope:
                        scope.pop()
                elif line.startswith("$var"):
                    parts = line.split()
                    signal_id = parts[3]
                    name = parts[4]
                    full_name = "/".join(scope + [name])
                    data.signal_ids[full_name] = signal_id
                    data.id_name[signal_id] = full_name
                continue

            if line.startswith("#"):
                time = int(line[1:])
                if not data.times or data.times[-1] != time:
                    data.times.append(time)
                continue

            if line.startswith("b"):
                value_text, signal_id = line.split()[:2]
                digits = value_text[1:]
                if all(character in "01" for character in digits):
                    value = int(digits, 2)
                else:
                    value = None
                data.changes[signal_id].append((time, value))
            elif line.startswith("s") and len(line) > 1 and not line.startswith("$"):
                parts = line.split()
                if len(parts) >= 2:
                    data.changes[parts[1]].append((time, parts[0][1:]))
            elif line[0] in "01xXzZ":
                if len(line) >= 2 and line[1] not in " \t":
                    value = int(line[0]) if line[0] in "01" else None
                    signal_id = line[1:]
                    data.changes[signal_id].append((time, value))
                else:
                    parts = line.split()
                    if len(parts) == 2:
                        value = int(parts[0]) if parts[0] in "01" else None
                        data.changes[parts[1]].append((time, value))

    if data.time_scale.strip() == "1ps":
        for signal_changes in data.changes.values():
            for index, (event_time, value) in enumerate(signal_changes):
                signal_changes[index] = (event_time // 1000, value)
        data.times = [event_time // 1000 for event_time in data.times]
    return data


def find_signal_id(data, suffix):
    matches = [
        signal_id
        for full_name, signal_id in data.signal_ids.items()
        if full_name.split("/")[-1] == suffix
    ]
    if not matches:
        matches = [
            signal_id
            for full_name, signal_id in data.signal_ids.items()
            if suffix in full_name
        ]
    if not matches:
        raise KeyError(f"VCD signal not found: {suffix}; available={sorted(data.signal_ids)}")
    return max(matches, key=lambda signal_id: len(data.changes.get(signal_id, [])))


def changes_for(data, suffix):
    return data.changes.get(find_signal_id(data, suffix), [])


def value_at(changes, time):
    value = changes[0][1] if changes else 0
    for event_time, event_value in changes:
        if event_time <= time:
            value = event_value
        else:
            break
    return value


def rising_pulses(changes):
    pulses = []
    previous = None
    start = None
    for event_time, value in changes:
        if value == 1 and previous == 0:
            start = event_time
        elif value == 0 and previous == 1 and start is not None:
            pulses.append({"start": start, "end": event_time, "width": event_time - start})
            start = None
        previous = value
    if start is not None:
        pulses.append({"start": start, "end": changes[-1][0], "width": None})
    return pulses


def level_runs(changes, target):
    runs = []
    start = None
    for index, (event_time, value) in enumerate(changes):
        if value == target and start is None:
            start = event_time
        elif value != target and start is not None:
            runs.append({"start": start, "end": event_time, "length": event_time - start})
            start = None
    if start is not None:
        end = changes[-1][0]
        runs.append({"start": start, "end": end, "length": end - start})
    return runs


def decode_frame(tx_changes, start_time, bit_time=BIT_TIME):
    tx_at = lambda sample_time: value_at(tx_changes, sample_time)
    if tx_at(start_time + bit_time // 2) != 0:
        return None

    bits = []
    for bit_index in range(8):
        sample_time = start_time + int(bit_time * (8.5 - bit_index))
        bits.append(tx_at(sample_time))
    stop_sample = tx_at(start_time + bit_time * 9 + bit_time // 2)
    if stop_sample != 1 or any(bit not in (0, 1) for bit in bits):
        return None

    byte_value = sum(bit << index for index, bit in enumerate(bits))
    return {
        "start": start_time,
        "stop_start": start_time + bit_time * 9,
        "end": start_time + bit_time * 10,
        "byte": byte_value,
        "bits_lsb_first": bits,
    }


def analyze_waveform(vcd_path, label):
    data = parse_vcd(vcd_path)
    tx_changes = changes_for(data, "tx")
    tx_edges = [(time, value) for time, value in tx_changes if value in (0, 1)]

    frame_start_changes = []
    frame_start_pulses = []
    try:
        frame_start_changes = changes_for(data, "frame_start")
        frame_start_pulses = rising_pulses(frame_start_changes)
    except KeyError:
        frame_start_changes = []

    candidate_starts = [pulse["start"] for pulse in frame_start_pulses]
    if not candidate_starts:
        candidate_starts = [time for time, value in tx_edges if value == 0]

    frames = []
    for start_time in candidate_starts:
        frame = decode_frame(tx_changes, start_time)
        if frame is not None:
            frames.append(frame)

    low_runs = level_runs(tx_edges, 0)
    high_runs = level_runs(tx_edges, 1)
    breaks = [
        run
        for run in low_runs
        if run["length"] >= FRAME_TIME
    ]

    status = {}
    for name in (
        "byte_accepted",
        "break_accepted",
        "break_rejected",
        "break_busy",
        "break_active",
        "break_done",
    ):
        try:
            changes = changes_for(data, name)
            status[name] = {
                "pulses": rising_pulses(changes),
                "changes": changes,
            }
        except KeyError:
            status[name] = {"pulses": [], "changes": []}

    accept_cycle_changes = changes_for(data, "break_accept_cycle")
    reject_count_changes = changes_for(data, "reject_count")
    cycle_count_changes = changes_for(data, "cycle_count")
    break_req_changes = changes_for(data, "break_req")
    break_req_pulses = rising_pulses(break_req_changes)
    tx_valid_changes = changes_for(data, "tx_valid")
    tx_valid_pulses = rising_pulses(tx_valid_changes)

    result = {
        "label": label,
        "vcd": vcd_path,
        "tx_edges": tx_edges,
        "low_runs": low_runs,
        "high_runs": high_runs,
        "frames": frames,
        "breaks": breaks,
        "status": {name: {"pulses": item["pulses"]} for name, item in status.items()},
        "break_accept_cycle_changes": accept_cycle_changes,
        "reject_count_changes": reject_count_changes,
        "cycle_count_changes": cycle_count_changes,
        "frame_start_pulses": frame_start_pulses,
        "break_req_pulses": break_req_pulses,
        "tx_valid_changes": tx_valid_changes,
        "tx_valid_pulses": tx_valid_pulses,
    }
    return result


def check_scenario(result, expected_bytes=(0xB5, 0x4A, 0x5A, 0xC3, 0x9C)):
    errors = []
    frames = result["frames"]
    decoded_bytes = [frame["byte"] for frame in frames]
    if decoded_bytes != list(expected_bytes):
        errors.append(f"decoded bytes {decoded_bytes!r} != expected {list(expected_bytes)!r}")

    baseline_starts = [frame["start"] for frame in frames[:2]]
    if len(baseline_starts) == 2:
        gap = baseline_starts[1] - baseline_starts[0]
        if gap != FRAME_TIME:
            errors.append(f"baseline back-to-back start gap {gap} != {FRAME_TIME}")

    stress_frame = next((frame for frame in frames if frame["byte"] == 0x5A), None)
    break_record = result["breaks"]
    if len(break_record) != 1:
        errors.append(f"expected exactly one break low run, got {break_record}")
    else:
        break_run = break_record[0]
        if break_run["length"] < FRAME_TIME:
            errors.append(f"break length {break_run['length']} < one frame {FRAME_TIME}")
        if break_run["length"] != BREAK_TIME:
            errors.append(f"break length {break_run['length']} != requested {BREAK_TIME}")
        if stress_frame is not None:
            if stress_frame["stop_start"] >= break_run["start"]:
                errors.append("break did not start after stress frame stop bit")
            idle_gap_after_stop = break_run["start"] - stress_frame["end"]
            if idle_gap_after_stop != BIT_TIME:
                errors.append(
                    f"idle interval after stop {idle_gap_after_stop} != {BIT_TIME}"
                )

    if result["breaks"]:
        break_run = result["breaks"][0]
        new_byte_during_break = [
            pulse
            for pulse in result.get("tx_valid_pulses", [])
            if break_run["start"] < pulse["start"] < break_run["end"]
            and (pulse["end"] is None or pulse["end"] >= break_run["end"])
        ]
        if len(new_byte_during_break) != 1:
            errors.append(
                "expected one held new-byte request during break before its end, "
                f"got {new_byte_during_break}"
            )

    accepted = result["status"]["break_accepted"]["pulses"]
    rejected = result["status"]["break_rejected"]["pulses"]
    if len(accepted) != 1:
        errors.append(f"expected one break accepted pulse, got {accepted}")
    if len(rejected) != 1:
        errors.append(f"expected one break rejected pulse, got {rejected}")

    request_pulses = result.get("break_req_pulses", [])
    if len(request_pulses) != 2:
        errors.append(f"expected two break request rising pulses, got {request_pulses}")

    if accepted and result["breaks"] and request_pulses and stress_frame is not None:
        accept_time = accepted[0]["start"]
        first_request_time = request_pulses[0]["start"]
        mid_offset = first_request_time - stress_frame["start"]
        valid_mid_offsets = {30, 50, 70, 90, 110, 130, 150, 170}
        if mid_offset not in valid_mid_offsets:
            errors.append(
                f"break request offset {mid_offset} is not a data-bit midpoint; "
                f"valid offsets={sorted(valid_mid_offsets)}"
            )
        if accept_time != first_request_time + BIT_TIME // 2:
            errors.append(
                f"accept at {accept_time} is not next clock after request at "
                f"{first_request_time} (expected {first_request_time + BIT_TIME // 2})"
            )
        if not (stress_frame["start"] < accept_time < stress_frame["end"]):
            errors.append(
                f"accept at {accept_time} outside stressed frame "
                f"{stress_frame['start']}..{stress_frame['end']}"
            )

    if rejected and result["breaks"] and len(request_pulses) >= 2:
        reject_time = rejected[0]["start"]
        break_run = result["breaks"][0]
        if not (break_run["start"] < reject_time < break_run["end"]):
            errors.append(f"reject at {reject_time} outside active break {break_run}")
        second_request_time = request_pulses[1]["start"]
        if reject_time != second_request_time + BIT_TIME // 2:
            errors.append(
                f"reject at {reject_time} not next clock after second request "
                f"{second_request_time} expected {second_request_time + BIT_TIME // 2}"
            )

    after_break = [frame for frame in frames if frame["byte"] in (0xC3, 0x9C)]
    if len(after_break) == 2 and result["breaks"]:
        break_end = result["breaks"][0]["end"]
        first_after = after_break[0]
        boundary_gap = first_after["start"] - break_end
        if boundary_gap != BIT_TIME:
            errors.append(
                f"waiting byte start boundary gap {boundary_gap} != recovery bit {BIT_TIME}"
            )

    reject_values = [value for _, value in result["reject_count_changes"]]
    if 1 not in reject_values:
        errors.append("reject_count never became 1")

    return errors


def write_json_report(results, path):
    serializable = []
    for result in results:
        serializable.append(
            {
                "label": result["label"],
                "vcd": result["vcd"],
                "frames": result["frames"],
                "breaks": result["breaks"],
                "status": result["status"],
                "reject_count_changes": result["reject_count_changes"],
                "break_accept_cycle_changes": result["break_accept_cycle_changes"],
            }
        )
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(serializable, handle, indent=2, ensure_ascii=False)
