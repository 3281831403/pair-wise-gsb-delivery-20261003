from __future__ import absolute_import
from __future__ import print_function

from veriloggen import *
import veriloggen
from veriloggen.pipeline.pipeline import Pipeline


def mkDesign(capacity=8):
    m = Module('tagged_rendezvous')
    clk = m.Input('CLK')
    rst = m.Input('RST')
    left = m.Input('left', 8)
    right = m.Input('right', 8)
    left_tag = m.Input('left_tag', 3)
    right_tag = m.Input('right_tag', 3)
    left_valid = m.Input('left_valid')
    right_valid = m.Input('right_valid')
    left_ready = m.Output('left_ready')
    right_ready = m.Output('right_ready')
    permit = m.Input('permit')
    total = m.Output('total', 16)
    total_tag = m.Output('total_tag', 3)
    total_valid = m.Output('total_valid')

    p = Pipeline(m, 'lanes', clk, rst, width=16, capacity=capacity)
    x = p.input(left, valid=left_valid, ready=left_ready, tag=left_tag)
    y = p.input(right, valid=right_valid, ready=right_ready, tag=right_tag)
    p(x + y).output(total, valid=total_valid, ready=permit,
                    tag=total_tag)
    p.make_always()
    return m


def mkTest(capacity=8):
    veriloggen.reset()
    m = Module('test')
    clk = m.Reg('CLK')
    rst = m.Reg('RST')
    left = m.Reg('left', 8)
    right = m.Reg('right', 8)
    left_tag = m.Reg('left_tag', 3)
    right_tag = m.Reg('right_tag', 3)
    left_valid = m.Reg('left_valid')
    right_valid = m.Reg('right_valid')
    permit = m.Reg('permit')
    left_ready = m.Wire('left_ready')
    right_ready = m.Wire('right_ready')
    total = m.Wire('total', 16)
    total_tag = m.Wire('total_tag', 3)
    total_valid = m.Wire('total_valid')

    design = mkDesign(capacity=capacity)
    uut = m.Instance(design, 'uut',
                     ports=connect_same_name(
                         clk, rst, left, right, left_tag, right_tag,
                         left_valid, right_valid, left_ready, right_ready,
                         permit, total, total_tag, total_valid))

    init = m.Initial()
    init.add(
        clk(0),
        rst(1),
        left(0),
        right(0),
        left_tag(0),
        right_tag(0),
        left_valid(0),
        right_valid(0),
        permit(0),
        Delay(1),
        clk(1),
        Delay(1),
        clk(0),
        rst(0),
    )

    def tick(lv, ltag, ld, rv, rtag, rd, p):
        init.add(
            left_valid(lv),
            left_tag(ltag),
            left(ld),
            right_valid(rv),
            right_tag(rtag),
            right(rd),
            permit(p),
            Delay(1),
            Systask('display', 'SAMPLE %0d %0d %0d %0d %0d',
                    left_ready & left_valid,
                    right_ready & right_valid,
                    total_valid, total_tag, total),
            clk(1),
            Delay(1),
            clk(0),
        )

    tick(1, 1, 11, 1, 2, 200, 0)
    tick(1, 2, 21, 1, 1, 100, 0)
    tick(0, 0, 0, 0, 0, 0, 0)
    tick(0, 0, 0, 0, 0, 0, 0)
    tick(0, 0, 0, 0, 0, 0, 1)
    tick(0, 0, 0, 0, 0, 0, 1)
    tick(0, 0, 0, 0, 0, 0, 0)

    init.add(
        Delay(1),
        Systask('finish'),
    )
    return m


def mkReuseTest():
    veriloggen.reset()
    m = Module('test')
    clk = m.Reg('CLK')
    rst = m.Reg('RST')
    left = m.Reg('left', 8)
    right = m.Reg('right', 8)
    left_tag = m.Reg('left_tag', 3)
    right_tag = m.Reg('right_tag', 3)
    left_valid = m.Reg('left_valid')
    right_valid = m.Reg('right_valid')
    permit = m.Reg('permit')
    left_ready = m.Wire('left_ready')
    right_ready = m.Wire('right_ready')
    total = m.Wire('total', 16)
    total_tag = m.Wire('total_tag', 3)
    total_valid = m.Wire('total_valid')

    design = mkDesign(capacity=8)
    uut = m.Instance(design, 'uut',
                     ports=connect_same_name(
                         clk, rst, left, right, left_tag, right_tag,
                         left_valid, right_valid, left_ready, right_ready,
                         permit, total, total_tag, total_valid))

    init = m.Initial()
    init.add(
        clk(0),
        rst(1),
        Delay(1),
        clk(1),
        Delay(1),
        clk(0),
        rst(0),
    )

    def tick(lv, ltag, ld, rv, rtag, rd, p):
        init.add(
            left_valid(lv),
            left_tag(ltag),
            left(ld),
            right_valid(rv),
            right_tag(rtag),
            right(rd),
            permit(p),
            Delay(1),
            Systask('display', 'SAMPLE %0d %0d %0d %0d %0d',
                    left_ready & left_valid,
                    right_ready & right_valid,
                    total_valid, total_tag, total),
            clk(1),
            Delay(1),
            clk(0),
        )

    tick(1, 1, 11, 1, 1, 100, 0)
    tick(1, 1, 21, 0, 0, 0, 0)
    tick(0, 0, 0, 1, 1, 200, 0)
    tick(0, 0, 0, 0, 0, 0, 1)
    tick(0, 0, 0, 0, 0, 0, 1)
    tick(0, 0, 0, 0, 0, 0, 0)

    init.add(
        Delay(1),
        Systask('finish'),
    )
    return m
