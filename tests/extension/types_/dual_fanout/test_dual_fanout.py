from __future__ import absolute_import
from __future__ import print_function

import os
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[4]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import veriloggen
from veriloggen.types.dual_fanout import mkDualFanout


HERE = pathlib.Path(__file__).resolve().parent
TESTBENCH = HERE / 'dual_fanout_tb.v'


def _tool_path(env_name, executable):
    configured = os.environ.get(env_name)
    if configured:
        return pathlib.Path(configured)
    found = shutil.which(executable)
    if found is None:
        pytest.skip('%s is required for the dual-fanout simulation' % executable)
    return pathlib.Path(found)


def _run_tool(tool, arguments, cwd):
    command = [str(tool)]
    if tool.suffix.lower() in ('.cmd', '.bat'):
        command = ['cmd.exe', '/c', str(tool)]
    command.extend(str(argument) for argument in arguments)
    return subprocess.run(
        command,
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=180,
    )


def _metric(output, name):
    match = re.search(r'^METRIC_%s\s+(.*)$' % re.escape(name), output, re.MULTILINE)
    assert match is not None, 'missing METRIC_%s in simulation output' % name
    values = {}
    for key, value in re.findall(r'([A-Za-z_][A-Za-z0-9_]*)=([0-9]+)', match.group(1)):
        values[key] = int(value)
    return values


def test_dual_fanout_independent_acknowledged_branches(tmp_path):
    veriloggen.reset()

    dut = mkDualFanout(
        name='dual_fanout',
        datawidth=32,
        seqwidth=8,
        depth=8,
        countwidth=16,
    )
    dut_file = tmp_path / 'dual_fanout.v'
    dut_file.write_text(dut.to_verilog(), encoding='utf-8')

    iverilog = _tool_path('DUAL_FANOUT_IVERILOG', 'iverilog')
    vvp = _tool_path('DUAL_FANOUT_VVP', 'vvp')
    simulation_file = tmp_path / 'dual_fanout.vvp'

    compile_result = _run_tool(
        iverilog,
        ['-g2012', '-Wall', '-o', simulation_file, dut_file, TESTBENCH],
        tmp_path,
    )
    assert compile_result.returncode == 0, compile_result.stderr
    assert simulation_file.exists(), 'iverilog did not produce %s' % simulation_file

    simulation_result = _run_tool(vvp, [simulation_file], tmp_path)
    output = simulation_result.stdout + '\n' + simulation_result.stderr
    assert simulation_result.returncode == 0, output

    for marker in ('REPLAY_PASS', 'PERF_PASS', 'SINGLE_PASS', 'TEST_PASS'):
        assert marker in output, output

    replay = _metric(output, 'REPLAY')
    assert replay['items'] == 40
    assert replay['burst'] == 24
    assert 0 <= replay['first_blocked_seq'] < replay['items']
    assert replay['max_slow_occupancy'] == 8
    assert replay['max_fast_occupancy'] <= 8

    perf = _metric(output, 'PERF')
    assert perf['items'] == 64
    assert perf['source_span'] == perf['items']
    assert perf['fast_span'] == perf['items']
    assert perf['slow_span'] == perf['items']
    assert perf['items'] * 100 >= perf['source_span'] * 95
    assert perf['max_fast_latency'] <= 2
    assert perf['max_slow_latency'] <= 2

    single = _metric(output, 'SINGLE')
    assert single['items'] == 32
    assert single['span'] == single['items']
    assert single['max_interval'] == 1
    assert single['fast_unconsumed'] == 0
    assert single['slow_recv'] == 0


def test_dual_fanout_rejects_invalid_depth():
    with pytest.raises(ValueError):
        mkDualFanout(depth=6)
