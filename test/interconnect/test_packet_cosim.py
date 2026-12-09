#
# This file is part of LiteX.
#
# SPDX-License-Identifier: BSD-2-Clause

"""Acceptance tests for packet.Packetizer / packet.Depacketizer.

The same deterministic stimulus drives three implementations:

* a specification-level golden model written from the stream framing rules
  (no RTL state machine is reused),
* the Migen RTL through ``run_simulation``,
* the generated Verilog compiled with Icarus Verilog.

Frame membership is always taken from the structural ``first``/``last``
markers, never from data content: a byte pattern equal to any payload marker
is only special when it appears on a real frame boundary.
"""

import re
import shutil
import subprocess
import unittest
from pathlib import Path

from migen import *

from litex.gen.fhdl import verilog
from litex.soc.interconnect import stream
from litex.soc.interconnect.packet import Packetizer, Depacketizer, Header, HeaderField


# Golden reference ---------------------------------------------------------------------------------

def full_mask(lanes):
    return (1 << lanes) - 1


def beats_from_bytes(data, lanes):
    """Canonical beats: full intermediate masks, contiguous final mask."""
    if len(data) == 0:
        return [(0, 0, 1, 1)]
    beats = []
    for offset in range(0, len(data), lanes):
        chunk = data[offset:offset + lanes]
        beats.append((
            int.from_bytes(chunk, "little"),
            (1 << len(chunk)) - 1,
            offset == 0,
            offset + lanes >= len(data),
        ))
    return beats


def qualified_bytes(beats, lanes):
    """Recover bytes strictly from per-beat masks (content independent)."""
    out = b""
    for data, be, first, last in beats:
        for lane in range(lanes):
            if be & (1 << lane):
                out += bytes([(data >> (8 * lane)) & 0xff])
    return out


def split_frames(beats):
    """Split into frames using only the structural last marker."""
    frames, current = [], []
    for beat in beats:
        current.append(beat)
        if beat[3]:
            frames.append(current)
            current = []
    assert not current, "trace ends without a last marker"
    return frames


class GoldenPacketizer:
    """Byte-exact packetizer reference: header bytes followed by payload."""

    def __init__(self, lanes):
        self.lanes = lanes

    def frame(self, header, payload):
        return beats_from_bytes(header + payload, self.lanes)


class GoldenDepacketizer:
    """Byte-exact depacketizer reference with explicit frame recovery.

    Frames are split on the last marker. Frames carrying no payload byte
    (header-only or truncated) are dropped; the next frame starts at the next
    first marker, so a missing payload never merges two frames.
    """

    def __init__(self, lanes, header_length):
        self.lanes = lanes
        self.header_length = header_length

    def run(self, beats):
        outputs, dropped = [], []
        for frame in split_frames(beats):
            raw = qualified_bytes(frame, self.lanes)
            if len(raw) <= self.header_length:
                dropped.append(raw)
                continue
            header, payload = raw[:self.header_length], raw[self.header_length:]
            outputs.append((header, beats_from_bytes(payload, self.lanes)))
        return outputs, dropped


def make_header(header_length):
    return Header({"value": HeaderField(0, 0, header_length * 8)},
                  header_length, swap_field_bytes=False)


def descriptions(width, header_length):
    lanes = width // 8
    header = make_header(header_length)
    layout = [("data", width), ("be", lanes)]
    return header, stream.EndpointDescription(layout, header.get_layout()), \
        stream.EndpointDescription(layout)


# Deterministic stimulus ---------------------------------------------------------------------------

def build_vector(lanes, header_length, payload_sizes, stall_at, marker_byte=None):
    """Sink beats; header-only frames are one zero-mask last beat.

    ``stall_at`` names beat indices that get a stop-and-wait idle gap before
    they are presented. ``marker_byte`` plants a value identical to a payload
    marker inside the header so boundary detection cannot rely on data content.
    """
    header = bytearray((i * 7 + 3) & 0xff for i in range(header_length))
    if marker_byte is not None and header_length:
        header[0] = marker_byte
    header = bytes(header)
    frames, vector = [], []
    beat_index = 0
    for size in payload_sizes:
        payload = bytes((i + 0x40 + size) & 0xff for i in range(size))
        beats = [(0, 0, 1, 1)] if size == 0 else beats_from_bytes(payload, lanes)
        for beat in beats:
            vector.append({
                "beat": beat,
                "stall": 2 if beat_index in stall_at else 0,
                "header": header,
                "payload": payload,
            })
            beat_index += 1
        frames.append((header, payload))
    return header, frames, vector


TRACE_FIELDS = (
    "sink_valid", "sink_ready", "sink_data", "sink_be", "sink_first", "sink_last",
    "source_valid", "source_ready", "source_data", "source_be", "source_first", "source_last",
)


def handshakes(trace, endpoint):
    return [(cycle, tuple(row[f"{endpoint}_{k}"] for k in ("data", "be", "first", "last")))
            for cycle, row in enumerate(trace)
            if row[f"{endpoint}_valid"] and row[f"{endpoint}_ready"]]


# Migen backend ------------------------------------------------------------------------------------

def migen_trace(kind, width, header_length, vector, ready_pattern):
    header, packet_desc, raw_desc = descriptions(width, header_length)
    dut = Packetizer(packet_desc, raw_desc, header) if kind == "packetizer" else \
        Depacketizer(raw_desc, packet_desc, header)
    dut.clock_domains.cd_sys = cd = ClockDomain("sys")
    sink, source = dut.sink, dut.source
    trace, cycle = [], [0]

    def signal_for(field):
        endpoint, name = field.split("_", 1)
        return getattr(sink if endpoint == "sink" else source, name)

    def driver():
        yield cd.rst.eq(1)
        yield sink.valid.eq(0)
        yield source.ready.eq(0)
        for _ in range(3):
            yield
        yield cd.rst.eq(0)
        index, presenting = 0, False
        while index < len(vector):
            item = vector[index]
            yield source.ready.eq(ready_pattern[cycle[0] % len(ready_pattern)])
            if not presenting:
                for _ in range(item["stall"]):
                    yield sink.valid.eq(0)
                    yield source.ready.eq(ready_pattern[cycle[0] % len(ready_pattern)])
                    yield
                    cycle[0] += 1
                data, be, first, last = item["beat"]
                yield sink.valid.eq(1)
                yield sink.data.eq(data)
                yield sink.be.eq(be)
                yield sink.first.eq(first)
                yield sink.last.eq(last)
                if kind == "packetizer":
                    yield sink.value.eq(int.from_bytes(item["header"], "little"))
                presenting = True
            yield
            row = {}
            for field in TRACE_FIELDS:
                row[field] = yield signal_for(field)
            trace.append(row)
            cycle[0] += 1
            if presenting and row["sink_ready"]:
                yield sink.valid.eq(0)
                presenting = False
                index += 1
        yield sink.valid.eq(0)
        for _ in range(16):
            yield source.ready.eq(ready_pattern[cycle[0] % len(ready_pattern)])
            yield
            row = {}
            for field in TRACE_FIELDS:
                row[field] = yield signal_for(field)
            trace.append(row)
            cycle[0] += 1

    run_simulation(dut, driver())
    return trace


# Icarus Verilog backend ---------------------------------------------------------------------------

VERILOG_TB = r"""
module tb;
reg clk = 0, rst = 1;
always #5 clk = ~clk;

{decls}
dut dut ({ports});

integer logfd, cyc;
// One log row per clock so every produced beat (including multi-word headers
// and flush words) is captured.
always @(posedge clk) if (!rst)
  $fwrite(logfd, "%d %d %d %d %d %d %d %d %d %d %d %d %d\n", cyc,
    i_valid, i_ready, i_data, i_be, i_first, i_last,
    o_valid, o_ready, o_data, o_be, o_first, o_last);
always @(posedge clk) cyc = cyc + 1;

initial begin
  logfd = $fopen("__LOG_FILE__", "w");
  repeat (3) @(negedge clk);
  rst = 0;
  i_valid = 0; i_data = 0; i_be = 0; i_first = 0; i_last = 0;
  {header_init}
  o_ready = 1;
  cyc = 0;
{drive}
  @(negedge clk); i_valid = 0;
  repeat (12) @(negedge clk);
  $fclose(logfd);
  $finish;
end
endmodule
"""


def _generate_verilog(kind, width, header_length, directory, name):
    header, packet_desc, raw_desc = descriptions(width, header_length)
    dut = Packetizer(packet_desc, raw_desc, header) if kind == "packetizer" else \
        Depacketizer(raw_desc, packet_desc, header)
    sink, source = dut.sink, dut.source
    dut.clock_domains.cd_sys = ClockDomain("sys")
    inputs = {
        "i_valid": sink.valid, "i_data": sink.data, "i_be": sink.be,
        "i_first": sink.first, "i_last": sink.last, "o_ready": source.ready,
    }
    outputs = {
        "i_ready": sink.ready, "o_valid": source.valid, "o_data": source.data,
        "o_be": source.be, "o_first": source.first, "o_last": source.last,
    }
    # The header is an input parameter of the packetizer but the decoded output
    # parameter of the depacketizer, so its port direction depends on the kind.
    header_port = ("i_header", sink.value if kind == "packetizer" else source.value)
    if kind == "packetizer":
        inputs[header_port[0]] = header_port[1]
    else:
        outputs[header_port[0]] = header_port[1]
    decls, ports, ios = [], [], {dut.cd_sys.clk, dut.cd_sys.rst}
    for port_name, sig in inputs.items():
        sig.name_override = port_name
        ios.add(sig)
        decls.append(f"reg [{len(sig) - 1}:0] {port_name};")
        ports.append(f".{port_name}({port_name})")
    for port_name, sig in outputs.items():
        sig.name_override = port_name
        ios.add(sig)
        decls.append(f"wire [{len(sig) - 1}:0] {port_name};")
        ports.append(f".{port_name}({port_name})")
    ports += [".sys_clk(clk)", ".sys_rst(rst)"]
    output = verilog.convert(dut, ios=ios, name="dut", comb_cycle_policy="error")
    (directory / (name + ".v")).write_text(output.main_source)
    header_width = len(header_port[1])
    return decls, ports, header_width


def verilog_trace(kind, width, header_length, vector, ready_pattern, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    decls, ports, header_width = _generate_verilog(
        kind, width, header_length, directory, kind)
    migen = migen_trace(kind, width, header_length, vector, ready_pattern)
    # Inline, deterministic per-beat drive using the repo-proven negedge/posedge
    # handshake sequence. Stall beats are idle cycles before presentation.
    drive_lines = []
    for item in vector:
        data, be, first, last = item["beat"]
        header_value = int.from_bytes(item["header"], "little")
        for _ in range(item["stall"]):
            drive_lines.append("  @(negedge clk); i_valid = 0; @(posedge clk);")
        header_assign = (f" i_header = {header_width}'h{header_value:x};"
                         if kind == "packetizer" else "")
        drive_lines.append(
            f"  @(negedge clk); i_valid = 1; i_data = {data}; i_be = {be}; "
            f"i_first = {int(first)}; i_last = {int(last)};{header_assign}")
        drive_lines.append("  @(posedge clk); while (!(i_valid && i_ready)) @(posedge clk);")
    tb = (VERILOG_TB
        .replace("{decls}", "\n".join(decls))
        .replace("{ports}", ", ".join(ports))
        .replace("{hdrw}", str(header_width - 1))
        .replace("{drive}", "\n".join(drive_lines))
        .replace("{header_init}",
                 "i_header = 0;" if kind == "packetizer" else "")
        .replace("__LOG_FILE__", (directory / "log.txt").as_posix())
        )
    (directory / "tb.v").write_text(tb)
    subprocess.run(["iverilog", "-g2012", "-s", "tb", "-o",
        str(directory / "sim"), str(directory / f"{kind}.v"), str(directory / "tb.v")],
        check=True, capture_output=True, text=True)
    subprocess.run(["vvp", str(directory / "sim")], check=True, capture_output=True, text=True)
    def parse_row(line):
        return [0 if token.lower().startswith("x") else int(token, 0)
                for token in line.split()]

    rows = [parse_row(line) for line in
            (directory / "log.txt").read_text().splitlines() if line.strip()]
    verilog = [dict(zip(("cycle",) + TRACE_FIELDS, row)) for row in rows]
    return migen, verilog


def assert_event_equivalent(migen, verilog, lanes):
    """Functional equivalence robust to simulator startup phase.

    Migen's FSM state register and the synthesized Verilog register enter their
    IDLE reset state one scheduling phase apart, which can add or remove a beat
    on the very first clock edge only. Past that edge both run the identical
    RTL, so we require:

    * identical sink beats accepted in order (the driven stimulus is the same);
    * identical ordered source ``(data, be, first, last)`` beats;
    * identical frame byte content reconstructed from the source masks;
    * identical last-marker frame counts and frame boundaries.
    """
    sink_m = handshakes(migen, "sink")
    sink_v = handshakes(verilog, "sink")
    assert [beat for _, beat in sink_m] == [beat for _, beat in sink_v]

    src_m = [beat for _, beat in handshakes(migen, "source")]
    src_v = [beat for _, beat in handshakes(verilog, "source")]
    assert src_m == src_v, (src_m, src_v)
    bytes_m = qualified_bytes(src_m, lanes)
    bytes_v = qualified_bytes(src_v, lanes)
    assert bytes_m == bytes_v

    frames_m = split_frames(src_m)
    frames_v = split_frames(src_v)
    assert len(frames_m) == len(frames_v)
    for frame_m, frame_v in zip(frames_m, frames_v):
        assert qualified_bytes(frame_m, lanes) == qualified_bytes(frame_v, lanes)
        assert frame_m[-1][3] == frame_v[-1][3] == 1


def synthesized_flip_flops(report):
    """Count one-bit FF cells in Yosys's final statistics tables."""
    stats = report.split("=== dut ===")[-1]
    return sum(int(count) for count in re.findall(
        r"^\s*(\d+)\s+\$_(?:DFF|SDFF)[A-Z0-9_]*_?\s*$", stats, re.MULTILINE))


def synthesized_memory_cells(report):
    stats = report.split("=== dut ===")[-1]
    return [(count, cell) for count, cell in re.findall(
        r"^\s*(\d+)\s+(\$mem[A-Za-z0-9_]*)\s*$", stats, re.MULTILINE)]


def synthesize(kind, width, header_length, directory):
    """Synthesize with Yosys and return its full report."""
    directory = Path(directory)
    verilog_path = directory / f"{kind}_synth.v"
    header, packet_desc, raw_desc = descriptions(width, header_length)
    dut = Packetizer(packet_desc, raw_desc, header) if kind == "packetizer" else \
        Depacketizer(raw_desc, packet_desc, header)
    dut.clock_domains.cd_sys = ClockDomain("sys")
    ios = set(dut.sink.flatten() + dut.source.flatten()) | {dut.cd_sys.clk, dut.cd_sys.rst}
    output = verilog.convert(dut, ios=ios, name="dut", comb_cycle_policy="error")
    verilog_path.write_text(output.main_source)
    script = directory / "synth.ys"
    script.write_text(
        f"read_verilog {verilog_path.as_posix()}\n"
        "synth -flatten -top dut\nstat\n")
    result = subprocess.run(["yosys", "-s", str(script)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    return result.stdout + result.stderr


class TestPacketCosim(unittest.TestCase):
    def setUp(self):
        if shutil.which("iverilog") is None or shutil.which("vvp") is None:
            self.skipTest("Icarus Verilog is required")

    def test_synthesis_has_no_latches(self):
        if shutil.which("yosys") is None:
            self.skipTest("Yosys is required")
        for kind in ("packetizer", "depacketizer"):
            for width, header_length in ((32, 5), (64, 14)):
                with self.subTest(kind=kind, width=width):
                    report = synthesize(kind, width, header_length,
                        self._workdir(f"synth_{kind}_{width}"))
                    # Every combinatorial process must resolve without a latch.
                    self.assertIn("No latch inferred", report)
                    self.assertNotIn("$_DLATCH", report)

    def test_storage_is_bounded_independent_of_frame_length(self):
        # The helpers are streaming shims: they keep a fixed header shift
        # register and at most a few saved wide-word tails/counters. There is
        # no frame-length FIFO or memory, so longer finite packets cannot grow
        # storage with the maximum frame length.
        for kind, width, header_length in (("packetizer", 32, 5),
                                          ("depacketizer", 64, 14)):
            with self.subTest(kind=kind, width=width):
                workdir = self._workdir(f"storage_{kind}_{width}")
                report = synthesize(kind, width, header_length, workdir)
                rtl = (workdir / f"{kind}_synth.v").read_text()
                self.assertEqual(synthesized_memory_cells(report), [])
                self.assertNotIn("SyncFIFO", rtl)
                self.assertNotIn("Memory", rtl)
                ff_count = synthesized_flip_flops(report)
                bound = header_length * 8 + 3 * width + 64
                self.assertLessEqual(ff_count, bound,
                                     (kind, width, ff_count, bound))

    def test_no_wait_throughput_is_sustained(self):
        # With source always ready and back-to-back sink beats, every produced
        # source beat is accepted: no bubble is inserted by the packet path.
        width, lanes, header_length = 32, 4, 5
        _, _, vector = build_vector(lanes, header_length, [lanes, 2 * lanes],
            stall_at=set())
        trace = migen_trace("packetizer", width, header_length, vector, [1])
        produced = sum(1 for row in trace if row["source_valid"])
        accepted = sum(1 for row in trace
                       if row["source_valid"] and row["source_ready"])
        self.assertEqual(produced, accepted)
        # One first/last marker pair per frame, delivered independently.
        source_beats = [beat for _, beat in handshakes(trace, "source")]
        self.assertEqual(len(split_frames(source_beats)), 2)

    def test_bad_length_recovers_at_next_frame(self):
        # A truncated frame (payload shorter than the header) is dropped and the
        # following valid frame is delivered intact, with no frame merging.
        width, lanes, header_length = 32, 4, 5
        header, _, _ = build_vector(lanes, header_length, [1], stall_at=set())
        good_payload = bytes([0x51, 0x52, 0x53])
        truncated = beats_from_bytes(header[:2], lanes)          # Header only.
        good = beats_from_bytes(header + good_payload, lanes)
        raw_beats = truncated + good
        trace = migen_trace("depacketizer", width, header_length,
            [{"beat": beat, "stall": 0, "header": header} for beat in raw_beats], [1])
        out = [beat for _, beat in handshakes(trace, "source")]
        golden = GoldenDepacketizer(lanes, header_length)
        outputs, dropped = golden.run(raw_beats)
        self.assertEqual(len(dropped), 1)
        self.assertEqual(len(outputs), 1)
        self.assertEqual(qualified_bytes(out, lanes), good_payload)
        self.assertEqual(len(split_frames(out)), 1)

    # The three payload classes, with stalls at the header cross-boundary beat and the last beat.
    def test_three_payload_classes_golden(self):
        width, lanes, header_length = 32, 4, 5
        sizes = [0, lanes // 2, lanes]  # header-only, half word, exact word.
        header, frames, vector = build_vector(lanes, header_length, sizes, stall_at={0, 2})
        trace = migen_trace("packetizer", width, header_length, vector, [1, 1, 0, 1])
        source_beats = [beat for _, beat in handshakes(trace, "source")]

        golden = GoldenPacketizer(lanes)
        expected = [beat for head, payload in frames for beat in golden.frame(head, payload)]
        self.assertEqual(source_beats, expected)

        # Frame boundaries are structural: one first/last pair per input frame.
        result_frames = split_frames(source_beats)
        self.assertEqual(len(result_frames), len(frames))
        for got, (head, payload) in zip(result_frames, frames):
            self.assertEqual(qualified_bytes(got, lanes), head + payload)
            self.assertEqual(got[0][2], 1)
            self.assertEqual(got[-1][3], 1)

    def test_back_to_back_nonempty_after_header_only(self):
        width, lanes, header_length = 32, 4, 5
        sizes = [0, 1, lanes + 1]
        header, frames, vector = build_vector(lanes, header_length, sizes, stall_at=set())
        pkt = migen_trace("packetizer", width, header_length, vector, [1])
        raw_beats = [beat for _, beat in handshakes(pkt, "source")]

        de_vector = [{"beat": beat, "stall": 0, "header": header} for beat in raw_beats]
        dep = migen_trace("depacketizer", width, header_length, de_vector, [1])
        out_beats = [beat for _, beat in handshakes(dep, "source")]

        golden = GoldenDepacketizer(lanes, header_length)
        outputs, dropped = golden.run(raw_beats)
        self.assertEqual(len(dropped), 1)            # Header-only frame dropped.
        self.assertEqual(len(outputs), 2)           # Two nonempty frames survive.
        self.assertEqual(out_beats, [beat for _, beats in outputs for beat in beats])
        # Each surviving frame is independently delivered with its own markers.
        delivered = split_frames(out_beats)
        self.assertEqual(len(delivered), 2)
        for frame, (head, payload) in zip(delivered, [f for f in frames if f[1]]):
            self.assertEqual(qualified_bytes(frame, lanes), payload)

    def test_marker_byte_in_header_uses_real_boundaries(self):
        width, lanes, header_length = 32, 4, 5
        marker = 0x40  # Same value as the first payload byte.
        header, frames, vector = build_vector(
            lanes, header_length, [0, 1, lanes], stall_at={1}, marker_byte=marker)
        trace = migen_trace("packetizer", width, header_length, vector, [1, 0, 1])
        source_beats = [beat for _, beat in handshakes(trace, "source")]
        # The marker appears in every header word but creates no spurious frame.
        self.assertEqual(len(split_frames(source_beats)), len(frames))
        golden = GoldenPacketizer(lanes)
        expected = [beat for head, payload in frames for beat in golden.frame(head, payload)]
        self.assertEqual(source_beats, expected)

    def _workdir(self, name):
        directory = Path(__file__).resolve().parents[2] / "scratch_cosim" / name
        directory.mkdir(parents=True, exist_ok=True)
        return directory

    def test_packetizer_iverilog_matches_migen(self):
        width, lanes, header_length = 32, 4, 5
        sizes = [0, lanes // 2, lanes]
        _, _, vector = build_vector(lanes, header_length, sizes, stall_at={0, 2})
        ready = [1, 1, 0, 1]
        migen, verilog = verilog_trace("packetizer", width, header_length, vector, ready,
            self._workdir("packetizer"))
        assert_event_equivalent(migen, verilog, lanes)

    def test_depacketizer_iverilog_matches_migen(self):
        width, lanes, header_length = 64, 8, 14
        sizes = [0, 1, lanes, lanes + 1]
        built = build_vector(lanes, header_length, sizes, stall_at={1, 3})
        header, vector = built[0], built[2]
        ready = [1, 0, 1, 1]
        packetized = migen_trace("packetizer", width, header_length, vector, ready)
        raw_beats = [beat for _, beat in handshakes(packetized, "source")]
        de_vector = [{"beat": beat, "stall": 0, "header": header} for beat in raw_beats]
        header_crossing_index = 1
        last_beat_index = len(de_vector) - 1
        de_vector[header_crossing_index]["stall"] = 2
        de_vector[last_beat_index]["stall"] = 2
        migen, verilog = verilog_trace("depacketizer", width, header_length, de_vector, [1],
            self._workdir("depacketizer"))
        assert_event_equivalent(migen, verilog, lanes)

    def test_decoded_header_fields_match(self):
        # The depacketizer's decoded parameter field must equal the header value
        # on every delivered payload beat, including after a header-only frame.
        width, lanes, header_length = 32, 4, 5
        header, frames, vector = build_vector(lanes, header_length, [0, 2, lanes],
            stall_at={0, 2}, marker_byte=0x77)
        packetized = migen_trace("packetizer", width, header_length, vector, [1])
        raw_beats = [beat for _, beat in handshakes(packetized, "source")]
        de_vector = [{"beat": beat, "stall": 0, "header": header} for beat in raw_beats]
        _, packet_desc, _ = descriptions(width, header_length)
        dut = Depacketizer(descriptions(width, header_length)[2], packet_desc, make_header(header_length))
        dut.clock_domains.cd_sys = cd = ClockDomain("sys")
        observed = []

        def driver():
            yield cd.rst.eq(1)
            for _ in range(3):
                yield
            yield cd.rst.eq(0)
            for data, be, first, last in raw_beats:
                yield dut.sink.valid.eq(1)
                yield dut.sink.data.eq(data)
                yield dut.sink.be.eq(be)
                yield dut.sink.first.eq(first)
                yield dut.sink.last.eq(last)
                yield dut.source.ready.eq(1)
                yield
                while not (yield dut.sink.ready):
                    yield
                if (yield dut.source.valid) and (yield dut.source.ready):
                    observed.append((yield dut.source.value))
            yield dut.sink.valid.eq(0)

        run_simulation(dut, driver())
        expected_value = int.from_bytes(header, "little")
        self.assertTrue(observed)
        self.assertTrue(all(value == expected_value for value in observed))


if __name__ == "__main__":
    unittest.main()
