#
# This file is part of LiteX.
#
# Copyright (c) 2026 Florent Kermarrec <florent@enjoy-digital.fr>
# SPDX-License-Identifier: BSD-2-Clause

import unittest
import random
import os
import shutil
import subprocess
import tempfile

from migen import *

from litex.soc.cores.code_tmds import TMDSEncoder, control_tokens


# Reference Model ----------------------------------------------------------------------------------

def tmds_encode(d, c, de, cnt):
    """Pure-Python reference TMDS encoder (DVI 1.0).

    Returns (out10, new_cnt).
    """
    if not de:
        return control_tokens[c & 0x3], 0

    d   = d & 0xff
    n1d = bin(d).count("1")

    # Stage 1: q_m = XOR or XNOR chain, q_m[8] signals which.
    q_m = [d & 1] + [0]*8
    if n1d > 4 or (n1d == 4 and (d & 1) == 0):
        for i in range(1, 8):
            q_m[i] = q_m[i-1] ^ ((d >> i) & 1) ^ 1
        q_m[8] = 0
    else:
        for i in range(1, 8):
            q_m[i] = q_m[i-1] ^ ((d >> i) & 1)
        q_m[8] = 1

    n1 = sum(q_m[:8])
    n0 = 8 - n1

    # Stage 2: DC-balance.
    if cnt == 0 or n1 == n0:
        out9 = 1 ^ q_m[8]
        out8 = q_m[8]
        if q_m[8]:
            out07   = q_m[:8]
            new_cnt = cnt + n1 - n0
        else:
            out07   = [1 ^ b for b in q_m[:8]]
            new_cnt = cnt + n0 - n1
    elif (cnt > 0 and n1 > n0) or (cnt < 0 and n0 > n1):
        out9    = 1
        out8    = q_m[8]
        out07   = [1 ^ b for b in q_m[:8]]
        new_cnt = cnt + 2*q_m[8] + n0 - n1
    else:
        out9    = 0
        out8    = q_m[8]
        out07   = q_m[:8]
        new_cnt = cnt - 2*(1 - q_m[8]) + n1 - n0

    out = (out9 << 9) | (out8 << 8)
    for i, b in enumerate(out07):
        out |= (b & 1) << i
    return out, new_cnt


# Helpers ------------------------------------------------------------------------------------------

# The hardware TMDSEncoder has a 4-stage pipeline (d → q_m → q_m_r → out, and a matching 3-stage
# pipeline on c/de before the final stage).
TMDS_LATENCY = 4


def run_encoder(items, flush=TMDS_LATENCY + 4):
    """Drive `items` = list of (d, c, de) through a TMDSEncoder and return sampled `out` per cycle."""
    dut     = TMDSEncoder()
    outputs = []

    def pump():
        for d, c, de in items:
            yield dut.d.eq(d)
            yield dut.c.eq(c)
            yield dut.de.eq(de)
            yield
            outputs.append((yield dut.out))
        yield dut.de.eq(0)
        for _ in range(flush):
            yield
            outputs.append((yield dut.out))
    run_simulation(dut, pump())
    return outputs


def run_resync_events(events, flush=TMDS_LATENCY + 8, vcd_name=None):
    """Drive (d, c, de, resync) events and sample the output/status after each clock edge."""
    dut     = TMDSEncoder()
    records = []

    def sample():
        return {
            "out":  (yield dut.out),
            "busy": (yield dut.resync_busy),
            "done": (yield dut.resync_done),
        }

    def pump():
        yield dut.resync.eq(0)
        for d, c, de, resync in events:
            yield dut.d.eq(d)
            yield dut.c.eq(c)
            yield dut.de.eq(de)
            yield dut.resync.eq(resync)
            yield
            records.append((yield from sample()))
        yield dut.d.eq(0)
        yield dut.c.eq(0)
        yield dut.de.eq(0)
        yield dut.resync.eq(0)
        for _ in range(flush):
            yield
            records.append((yield from sample()))

    run_simulation(dut, pump(), vcd_name=vcd_name)
    return records


def active_resync_events():
    old_colors = [0x00]*7
    new_colors = [0x0f, 0xf0, 0x55, 0xaa]

    events = [(0, 0, 0, 0)]*TMDS_LATENCY
    events += [(d, 0, 1, 0) for d in old_colors]

    request_index = len(events)
    events.append((old_colors[-1], 0, 1, 1))
    # Colors presented immediately after the request are still inside the flush interval.
    events += [(0x7f, 0, 1, 0), (0xc3, 0, 1, 0)]
    # A different control value is sent before the encoder is ready for the new row.
    events += [(0, 2, 0, 0)]*3 + [(0, 3, 0, 0)]*2

    new_first = len(events)
    events += [(d, 0, 1, 0) for d in new_colors]
    return events, old_colors, new_colors, request_index, new_first


def blank_resync_events():
    old_colors = [0x00]*7
    new_colors = [0x0f, 0xf0, 0x55, 0xaa]

    events = [(0, 0, 0, 0)]*TMDS_LATENCY
    events += [(d, 0, 1, 0) for d in old_colors]

    # Request during real blanking, then keep sending blanking before the new row.
    events += [(0, 0, 0, 0)]*3
    request_index = len(events)
    events.append((0, 2, 0, 1))
    events += [(0, 1, 0, 0)]*4

    new_first = len(events)
    events += [(d, 0, 1, 0) for d in new_colors]
    return events, old_colors, new_colors, request_index, new_first


# Tests --------------------------------------------------------------------------------------------

class TestCodeTMDS(unittest.TestCase):
    def test_control_tokens(self):
        # Drive each of the 4 control codes with de=0 for a few cycles and check the matching
        # token appears on the output after the pipeline latency.
        items = []
        for c in range(4):
            items += [(0, c, 0)]*6
        outputs = run_encoder(items)

        for i in range(TMDS_LATENCY, len(items)):
            _, c, _ = items[i - TMDS_LATENCY]
            self.assertEqual(outputs[i], control_tokens[c],
                f"i={i} c={c}: got 0b{outputs[i]:010b}, want 0b{control_tokens[c]:010b}")

    def test_against_reference(self):
        # Fuzz 1000 random bytes against the reference model.
        prng  = random.Random(42)
        items = [(prng.randrange(256), 0, 1) for _ in range(1000)]

        # Prime pipeline with a few control cycles so the initial cnt is zero and well defined.
        priming = [(0, 0, 0)]*TMDS_LATENCY
        outputs = run_encoder(priming + items)

        cnt      = 0
        expected = []
        for d, c, de in priming + items:
            e, cnt = tmds_encode(d, c, de, cnt)
            expected.append(e)

        for i in range(TMDS_LATENCY, len(priming + items)):
            src = priming + items
            self.assertEqual(outputs[i], expected[i - TMDS_LATENCY],
                f"i={i} d=0x{src[i - TMDS_LATENCY][0]:02x}: "
                f"got 0b{outputs[i]:010b}, want 0b{expected[i - TMDS_LATENCY]:010b}")

    def test_de_transition(self):
        # Exiting the control region should reset cnt to 0, so a sequence starting from a
        # control→data transition must match the reference model starting at cnt=0.
        prng  = random.Random(7)
        datas = [(prng.randrange(256), 0, 1) for _ in range(64)]
        items = [(0, 0, 0)]*8 + datas
        outputs = run_encoder(items)

        cnt      = 0
        expected = []
        for d, c, de in items:
            e, cnt = tmds_encode(d, c, de, cnt)
            expected.append(e)

        for i in range(TMDS_LATENCY, len(items)):
            self.assertEqual(outputs[i], expected[i - TMDS_LATENCY])

    def _assert_resync_boundary(self, records, old_colors, new_colors, request_index, new_first):
        boundary = new_first + TMDS_LATENCY

        # The first new codeword is on the output beat marked by resync_done.  The marker is a
        # single pulse, and the encoder is no longer busy when it appears.
        done_indices = [index for index, record in enumerate(records) if record["done"]]
        self.assertEqual(done_indices, [boundary])
        self.assertEqual(records[boundary]["busy"], 0)
        self.assertEqual(records[request_index]["busy"], 1)

        # The unavailable interval starts right after the request and only emits valid control
        # tokens, including the different control value driven before recovery.
        gap = records[request_index + 1:boundary]
        self.assertTrue(gap)
        self.assertTrue(all(record["out"] in control_tokens for record in gap))
        self.assertIn(control_tokens[2], [record["out"] for record in gap])
        self.assertTrue(all(record["busy"] for record in gap))

        # The new row starts with cnt=0 and matches the independent reference codewords.
        cnt      = 0
        expected = []
        for d in new_colors:
            code, cnt = tmds_encode(d, 0, 1, cnt)
            expected.append(code)

        for offset, code in enumerate(expected):
            record = records[boundary + offset]
            self.assertEqual(record["out"], code,
                f"new color {offset} d=0x{new_colors[offset]:02x}")
            self.assertEqual(record["busy"], 0)
            self.assertEqual(record["done"], int(offset == 0))

        # The old row must have accumulated a non-zero disparity, and the new row must not
        # continue from it.  In particular, the stale pipeline codes differ from the recovered
        # codes even for the same new colors.
        old_cnt = 0
        for d in old_colors:
            _, old_cnt = tmds_encode(d, 0, 1, old_cnt)
        self.assertNotEqual(old_cnt, 0)

        stale_cnt = old_cnt
        stale_codes = []
        for d in new_colors:
            code, stale_cnt = tmds_encode(d, 0, 1, stale_cnt)
            stale_codes.append(code)

        self.assertNotEqual(stale_codes, expected)
        self.assertEqual(records[boundary + len(new_colors) - 1]["out"], expected[-1])

    def test_resync_during_active_row(self):
        events, old_colors, new_colors, request_index, new_first = active_resync_events()
        records = run_resync_events(events)
        self._assert_resync_boundary(
            records, old_colors, new_colors, request_index, new_first)
        gap_outputs = [
            record["out"] for record in records[request_index + 1:new_first + TMDS_LATENCY]
        ]
        self.assertIn(control_tokens[3], gap_outputs)

    def test_resync_from_real_blank(self):
        events, old_colors, new_colors, request_index, new_first = blank_resync_events()
        records = run_resync_events(events)
        self._assert_resync_boundary(
            records, old_colors, new_colors, request_index, new_first)

    def test_resync_verilog_generation(self):
        from litex.gen.fhdl import verilog

        dut = TMDSEncoder()
        dut.clock_domains.cd_sys = ClockDomain()
        ios = {
            dut.d, dut.c, dut.de, dut.resync,
            dut.out, dut.resync_busy, dut.resync_done,
            dut.cd_sys.clk,
        }
        source = str(verilog.convert(
            dut, ios=ios, name="tmds_resync", comb_cycle_policy="error"))

        self.assertIn("module tmds_resync", source)
        self.assertEqual(source.count("module tmds_resync"), 1)
        # All final-stage decisions, control tokens and pixel codes, share one sequential path.
        self.assertEqual(source.count("always @(posedge"), 1)
        self.assertEqual(source.count("always @(*)"), 1)
        self.assertIn("resync_busy", source)
        self.assertIn("resync_done", source)

    @unittest.skipUnless(shutil.which("yosys"), "yosys is required")
    def test_resync_synthesis_no_latch(self):
        from litex.gen.fhdl import verilog

        dut = TMDSEncoder()
        dut.clock_domains.cd_sys = ClockDomain()
        ios = {
            dut.d, dut.c, dut.de, dut.resync,
            dut.out, dut.resync_busy, dut.resync_done,
            dut.cd_sys.clk,
        }
        source = str(verilog.convert(
            dut, ios=ios, name="tmds_resync", comb_cycle_policy="error"))

        fd, path = tempfile.mkstemp(prefix="tmds-resync-", suffix=".v", dir=os.getcwd())
        try:
            with os.fdopen(fd, "w") as source_file:
                source_file.write(source)
            result = subprocess.run(
                ["yosys", "-p",
                    f'read_verilog "{path}"; hierarchy -top tmds_resync; '
                    "proc; opt; check -assert; stat"],
                capture_output=True, text=True)
        finally:
            os.unlink(path)

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("$dlatch", result.stdout)
        self.assertNotIn("$latch", result.stdout)


if __name__ == "__main__":
    unittest.main()
