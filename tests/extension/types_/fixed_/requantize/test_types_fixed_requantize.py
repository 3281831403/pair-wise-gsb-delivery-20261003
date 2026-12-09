from __future__ import absolute_import
from __future__ import print_function
import os
import re
import shutil
import subprocess
import sys

import veriloggen
import veriloggen.types.fixed as fixed

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import types_fixed_requantize


# (raw code, source point 3 -> destination point 0, 4-bit signed)
ROWS = [12, 20, -12, -20, -63, 60, 61, 83, -84, -2, -4, 4, 56]

# Round-half-even values and mutually-exclusive status flags produced by the
# pure-python reference model.  Status tuple is (exact, rounded, saturated).
EXPECTED_EVEN = {
    12: (2, (0, 1, 0)),
    20: (2, (0, 1, 0)),
    -12: (-2, (0, 1, 0)),
    -20: (-2, (0, 1, 0)),
    -63: (-8, (0, 1, 0)),
    60: (7, (0, 0, 1)),
    61: (7, (0, 0, 1)),
    83: (7, (0, 0, 1)),
    -84: (-8, (0, 0, 1)),
    -2: (0, (0, 1, 0)),
    -4: (0, (0, 1, 0)),
    4: (0, (0, 1, 0)),
    56: (7, (1, 0, 0)),
}

# Round-toward-zero never raises the magnitude at a half tie.
EXPECTED_ZERO = {
    12: (1, (0, 1, 0)),   # +1.5 truncates toward zero
    -12: (-1, (0, 1, 0)),  # -1.5 truncates toward zero
    20: (2, (0, 1, 0)),
    -20: (-2, (0, 1, 0)),
}


def _run_rtl(round_mode):
    veriloggen.reset()
    dut = types_fixed_requantize.mkLed(round_mode)
    dut_name = dut.name

    stimulus = "\n".join(
        "sample_in=%d; #2; "
        "$display(\"SAMPLE %%0d %%b %%b %%b\",quantized,exact,rounded,saturated);"
        % v for v in ROWS)
    bench = """module bench;
reg signed [9:0] sample_in=0;
reg CLK=0, RST=0;
wire signed [3:0] quantized;
wire exact, rounded, saturated;
%s dut(.CLK(CLK), .RST(RST), .sample_in(sample_in),
       .quantized(quantized), .exact(exact), .rounded(rounded),
       .saturated(saturated));
initial begin
%s
$finish;
end
endmodule
""" % (dut_name, stimulus)

    # Default temp roots can be read-only in restricted sandboxes; use a fixed
    # scratch directory under the repository root (outside pytest collection).
    base = os.environ.get('FIXED_REQUANTIZE_TMP')
    if base is None:
        repo_root = os.path.dirname(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.dirname(
                os.path.abspath(__file__)))))))
        base = os.path.join(repo_root, 'tmp', 'requantize_test')
    os.makedirs(base, exist_ok=True)
    tmpdir = os.path.join(base, round_mode)
    os.makedirs(tmpdir, exist_ok=True)
    try:
        dut_path = os.path.join(tmpdir, 'candidate.v')
        bench_path = os.path.join(tmpdir, 'bench.v')
        dut.to_verilog(dut_path)
        with open(bench_path, 'w') as f:
            f.write(bench)

        iverilog = shutil.which('iverilog')
        vvp = shutil.which('vvp')
        if not iverilog or not vvp:
            # Toolchain unavailable: the reference model below still runs.
            return None

        vvp_path = os.path.join(tmpdir, 'trace.vvp')
        subprocess.check_call(
            [iverilog, '-g2012', '-s', 'bench', '-o', vvp_path,
             dut_path, bench_path], cwd=tmpdir)
        log = subprocess.check_output([vvp, vvp_path], cwd=tmpdir,
                                      universal_newlines=True)
        out = {}
        for row, line in zip(ROWS,
                             re.findall(r'^SAMPLE (.+)$', log, re.M)):
            parts = list(map(int, line.split()))
            out[row] = (parts[0], tuple(parts[1:]))
        return out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_reference_model():
    # The pure-python model must agree with the documented expectation for
    # every stimulus row under round-half-even.
    for raw, (value, flags) in EXPECTED_EVEN.items():
        got = fixed._convert_int(raw, 3, 4, True, fixed.ROUND_EVEN)
        got_value, exact, rounded, saturated = got
        assert got_value == value, (raw, got_value, value)
        assert (exact, rounded, saturated) == flags, (raw, flags)


def test_round_toward_zero_model():
    for raw, (value, flags) in EXPECTED_ZERO.items():
        got_value, exact, rounded, saturated = fixed._convert_int(
            raw, 3, 4, True, fixed.ROUND_ZERO)
        assert got_value == value, (raw, got_value, value)
        assert (exact, rounded, saturated) == flags, (raw, flags)


def test_rtl_half_even():
    observed = _run_rtl(fixed.ROUND_EVEN)
    if observed is None:
        return
    assert observed == EXPECTED_EVEN


def test_rtl_round_toward_zero():
    observed = _run_rtl(fixed.ROUND_ZERO)
    if observed is None:
        return
    # Only check the half-tie rows where the two modes must differ.
    for raw, expected in EXPECTED_ZERO.items():
        assert observed[raw] == expected, (raw, observed[raw], expected)
