from __future__ import absolute_import
from __future__ import print_function

import re
import os

import veriloggen
from veriloggen import simulation

import tagged_rendezvous


def _samples(code):
    return [list(map(int, line.split()))
            for line in re.findall(r'^SAMPLE ([\d ]+)\r?$', code, re.M)]


def test_reversed_tags_and_held_output():
    veriloggen.reset()
    test = tagged_rendezvous.mkTest()
    outputfile = os.path.join(
        os.path.dirname(__file__), 'test_reversed_tags.out')
    code = simulation.Simulator(test).run(outputfile=outputfile)
    samples = _samples(code)

    assert samples[0][0:2] == [1, 1]
    assert samples[1][0:2] == [1, 1]

    assert samples[2][2:5] == [1, 1, 111]
    assert samples[3][2:5] == [1, 1, 111]
    assert samples[4][2:5] == [1, 1, 111]
    assert samples[5][2:5] == [1, 2, 221]
    assert samples[6][2] == 0


def test_tag_reuse_while_old_pair_is_pending():
    veriloggen.reset()
    test = tagged_rendezvous.mkReuseTest()
    outputfile = os.path.join(
        os.path.dirname(__file__), 'test_tag_reuse.out')
    code = simulation.Simulator(test).run(outputfile=outputfile)
    samples = _samples(code)

    assert samples[0][0:2] == [1, 1]
    assert samples[1][0:2] == [1, 0]
    assert samples[2][0:2] == [0, 1]

    assert samples[2][2:5] == [1, 1, 111]
    assert samples[3][2:5] == [1, 1, 111]
    assert samples[4][2:5] == [1, 1, 221]
    assert samples[5][2] == 0
