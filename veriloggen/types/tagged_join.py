from __future__ import absolute_import
from __future__ import print_function

from collections import OrderedDict
from math import ceil, log

import veriloggen.core.vtypes as vtypes
from veriloggen.seq.seq import Seq
from . import util


ACCEPTED = 'accepted'
WAITING = 'waiting'
REJECTED = 'rejected'


def _max_one(value):
    return max(int(value), 1)


def _width(value):
    return _max_one(int(ceil(log(max(int(value), 2), 2))) + 1)


def _or(*values):
    if not values:
        return vtypes.Int(0)
    if len(values) == 1:
        return values[0]
    return vtypes.OrList(*values)


def _and(*values):
    if not values:
        return vtypes.Int(1)
    if len(values) == 1:
        return values[0]
    return vtypes.AndList(*values)


def _first_match(valid, tags, tag, depth):
    index = vtypes.Int(depth - 1, _width(depth - 1))
    for i in reversed(range(depth)):
        index = vtypes.Mux(_and(valid[i], tags[i] == tag),
                           vtypes.Int(i, _width(depth - 1)), index)
    return index


def _first_free(valid, depth):
    index = vtypes.Int(depth - 1, _width(depth - 1))
    for i in reversed(range(depth)):
        index = vtypes.Mux(vtypes.Not(valid[i]),
                           vtypes.Int(i, _width(depth - 1)), index)
    return index


def _read_array(items, index, depth):
    value = items[depth - 1]
    for i in reversed(range(depth - 1)):
        value = vtypes.Mux(index == i, items[i], value)
    return value


class _TaggedJoinInterface(object):

    def __init__(self, valid, ready, tag, data, error=None):
        self.valid = valid
        self.ready = ready
        self.tag = tag
        self.data = data
        self.error = error

    @property
    def reject(self):
        return self.error


class TaggedJoin(object):
    """Match two tagged streams and emit accepted pairs in completion order."""

    def __init__(self, m=None, name='tagged_join', clk='CLK', rst='RST',
                 tagwidth=None, tag_width=None,
                 datawidth=None, data_width=None,
                 left_datawidth=None, right_datawidth=None,
                 left_data_width=None, right_data_width=None,
                 depth=4, capacity=None,
                 output_depth=None, out_depth=None,
                 left_prefix=None, right_prefix=None,
                 out_prefix=None):

        if m is None:
            self._init_model(tagwidth=tagwidth if tagwidth is not None else tag_width,
                             depth=depth if capacity is None else capacity)
            return

        if tagwidth is None:
            tagwidth = tag_width if tag_width is not None else 8
        if datawidth is None:
            datawidth = data_width if data_width is not None else 32
        if left_datawidth is None:
            left_datawidth = left_data_width if left_data_width is not None else datawidth
        if right_datawidth is None:
            right_datawidth = right_data_width if right_data_width is not None else datawidth
        if capacity is not None:
            depth = capacity
        if output_depth is None:
            output_depth = out_depth if out_depth is not None else depth

        depth = int(depth)
        output_depth = int(output_depth)
        if depth < 1:
            raise ValueError('depth must be positive.')
        if output_depth < 1:
            raise ValueError('output_depth must be positive.')
        if tagwidth < 1:
            raise ValueError('tagwidth must be positive.')
        if left_datawidth < 1 or right_datawidth < 1:
            raise ValueError('data widths must be positive.')

        self.m = m
        self.name = name
        self.clk = clk
        self.rst = rst
        self.tagwidth = tagwidth
        self.left_datawidth = left_datawidth
        self.right_datawidth = right_datawidth
        self.depth = depth
        self.output_depth = output_depth

        prefix = '' if name is None else str(name) + '_'
        if left_prefix is None:
            left_prefix = 'left'
        if right_prefix is None:
            right_prefix = 'right'
        if out_prefix is None:
            out_prefix = 'out'

        self.left_valid = m.Input(prefix + left_prefix + '_valid')
        self.left_ready = m.Output(prefix + left_prefix + '_ready')
        self.left_tag = m.Input(prefix + left_prefix + '_tag',
                                tagwidth)
        self.left_data = m.Input(prefix + left_prefix + '_data',
                                 left_datawidth)
        self.left_error = m.Output(prefix + left_prefix + '_error')

        self.right_valid = m.Input(prefix + right_prefix + '_valid')
        self.right_ready = m.Output(prefix + right_prefix + '_ready')
        self.right_tag = m.Input(prefix + right_prefix + '_tag',
                                 tagwidth)
        self.right_data = m.Input(prefix + right_prefix + '_data',
                                  right_datawidth)
        self.right_error = m.Output(prefix + right_prefix + '_error')

        self.out_valid = m.Output(prefix + out_prefix + '_valid')
        self.out_ready = m.Input(prefix + out_prefix + '_ready')
        self.out_tag = m.Output(prefix + out_prefix + '_tag',
                                tagwidth)
        self.out_left_data = m.Output(prefix + out_prefix + '_left_data',
                                      left_datawidth)
        self.out_right_data = m.Output(prefix + out_prefix + '_right_data',
                                       right_datawidth)
        self.out_data = m.Output(prefix + out_prefix + '_data',
                                 left_datawidth + right_datawidth)
        self.out_count = m.Output(prefix + out_prefix + '_count',
                                  _width(output_depth))

        self.occupancy = m.Output(prefix + 'occupancy',
                                  _width(2 * depth))

        self.cancel_valid = m.Input(prefix + 'cancel_valid')
        self.cancel_tag = m.Input(prefix + 'cancel_tag', tagwidth)
        self.cancel_side = m.Input(prefix + 'cancel_side', 2)

        self.l = _TaggedJoinInterface(
            self.left_valid, self.left_ready, self.left_tag, self.left_data,
            self.left_error)
        self.r = _TaggedJoinInterface(
            self.right_valid, self.right_ready, self.right_tag, self.right_data,
            self.right_error)
        self.out = _TaggedJoinInterface(
            self.out_valid, self.out_ready, self.out_tag, self.out_data)

        self.left = self.l
        self.right = self.r
        self.output = self.out
        self.in0 = self.l
        self.in1 = self.r
        self.deq = self.out

        self.left_mem_valid = [
            m.Reg(prefix + 'left_mem_valid_%d' % i, initval=0)
            for i in range(depth)]
        self.left_mem_tag = [
            m.Reg(prefix + 'left_mem_tag_%d' % i, tagwidth, initval=0)
            for i in range(depth)]
        self.left_mem_data = [
            m.Reg(prefix + 'left_mem_data_%d' % i, left_datawidth, initval=0)
            for i in range(depth)]

        self.right_mem_valid = [
            m.Reg(prefix + 'right_mem_valid_%d' % i, initval=0)
            for i in range(depth)]
        self.right_mem_tag = [
            m.Reg(prefix + 'right_mem_tag_%d' % i, tagwidth, initval=0)
            for i in range(depth)]
        self.right_mem_data = [
            m.Reg(prefix + 'right_mem_data_%d' % i, right_datawidth,
                  initval=0)
            for i in range(depth)]

        self.out_mem_tag = [
            m.Reg(prefix + 'out_mem_tag_%d' % i, tagwidth, initval=0)
            for i in range(output_depth)]
        self.out_mem_left_data = [
            m.Reg(prefix + 'out_mem_left_data_%d' % i, left_datawidth,
                  initval=0)
            for i in range(output_depth)]
        self.out_mem_right_data = [
            m.Reg(prefix + 'out_mem_right_data_%d' % i, right_datawidth,
                  initval=0)
            for i in range(output_depth)]

        self.out_head = m.Reg(prefix + 'out_head',
                              _width(output_depth), initval=0)
        self.out_tail = m.Reg(prefix + 'out_tail',
                              _width(output_depth), initval=0)
        self.out_entries = m.Reg(prefix + 'out_entries',
                                 _width(output_depth), initval=0)

        left_count = m.Wire(prefix + 'left_count',
                            _width(depth))
        right_count = m.Wire(prefix + 'right_count',
                             _width(depth))

        left_count.assign(sum([self.left_mem_valid[i]
                               for i in range(depth)],
                              vtypes.Int(0, _width(depth))))
        right_count.assign(sum([self.right_mem_valid[i]
                                for i in range(depth)],
                               vtypes.Int(0, _width(depth))))

        self.left_count = left_count
        self.right_count = right_count
        self.occupancy.assign(left_count + right_count)

        left_dup = _or(*[
            _and(self.left_mem_valid[i],
                 self.left_mem_tag[i] == self.left_tag)
            for i in range(depth)])
        right_dup = _or(*[
            _and(self.right_mem_valid[i],
                 self.right_mem_tag[i] == self.right_tag)
            for i in range(depth)])

        left_match = _or(*[
            _and(self.right_mem_valid[i],
                 self.right_mem_tag[i] == self.left_tag)
            for i in range(depth)])
        right_match = _or(*[
            _and(self.left_mem_valid[i],
                 self.left_mem_tag[i] == self.right_tag)
            for i in range(depth)])

        direct_match = _and(self.left_valid, self.right_valid,
                            self.left_tag == self.right_tag,
                            vtypes.Not(left_dup), vtypes.Not(right_dup))
        direct_space = self.out_entries < output_depth

        left_valid_eff = _and(self.left_valid, vtypes.Not(left_dup))
        right_valid_eff = _and(self.right_valid, vtypes.Not(right_dup))

        left_store_space = left_count < depth
        right_store_space = right_count < depth

        left_accept = m.Wire(prefix + 'left_accept')
        right_accept = m.Wire(prefix + 'right_accept')

        left_matching = _and(left_valid_eff, left_match)
        right_matching = _and(right_valid_eff, right_match)
        left_storing = _and(left_valid_eff, vtypes.Not(left_match),
                            left_store_space)
        right_storing = _and(right_valid_eff, vtypes.Not(right_match),
                             right_store_space)

        left_accept.assign(vtypes.Mux(
            direct_match,
            direct_space,
            vtypes.Mux(
                left_matching,
                vtypes.Mux(right_matching, direct_space,
                           vtypes.OrList(direct_space, right_storing)),
                vtypes.Mux(right_matching,
                           left_storing,
                           left_storing))))
        right_accept.assign(vtypes.Mux(
            direct_match,
            direct_space,
            vtypes.Mux(
                left_matching,
                vtypes.Mux(right_matching, vtypes.Int(0), right_storing),
                vtypes.Mux(right_matching,
                           vtypes.OrList(direct_space, left_storing),
                           right_storing))))

        self.left_ready.assign(vtypes.OrList(left_dup, left_accept))
        self.right_ready.assign(vtypes.OrList(right_dup, right_accept))
        self.left_error.assign(left_dup)
        self.right_error.assign(right_dup)

        left_free_index = _first_free(self.left_mem_valid, depth)
        right_free_index = _first_free(self.right_mem_valid, depth)
        left_match_index = _first_match(
            self.right_mem_valid, self.right_mem_tag, self.left_tag, depth)
        right_match_index = _first_match(
            self.left_mem_valid, self.left_mem_tag, self.right_tag, depth)

        left_store = _and(left_accept, vtypes.Not(left_matching),
                          vtypes.Not(direct_match))
        right_store = _and(right_accept, vtypes.Not(right_matching),
                           vtypes.Not(direct_match))

        match_push = vtypes.Mux(
            direct_match,
            left_accept,
            vtypes.Mux(left_matching, left_accept,
                       vtypes.Mux(right_matching, right_accept,
                                  vtypes.Int(0))))

        push_tag = vtypes.Mux(
            direct_match, self.left_tag,
            vtypes.Mux(left_matching, self.left_tag, self.right_tag))
        push_left_data = vtypes.Mux(
            direct_match, self.left_data,
            vtypes.Mux(left_matching, self.left_data,
                       _read_array(self.left_mem_data,
                                   right_match_index, depth)))
        push_right_data = vtypes.Mux(
            direct_match, self.right_data,
            vtypes.Mux(left_matching,
                       _read_array(self.right_mem_data,
                                   left_match_index, depth),
                       self.right_data))

        matched_left_index = right_match_index
        matched_right_index = left_match_index
        clear_left = _and(vtypes.Not(direct_match), vtypes.Not(left_matching),
                          right_matching, right_accept)
        clear_right = _and(vtypes.Not(direct_match), left_matching, left_accept)

        cancel_left = m.Wire(prefix + 'cancel_left')
        cancel_right = m.Wire(prefix + 'cancel_right')
        cancel_out = m.Wire(prefix + 'cancel_out')
        cancel_left.assign(_and(
            self.cancel_valid,
            vtypes.OrList(self.cancel_side == 0, self.cancel_side == 2)))
        cancel_right.assign(_and(
            self.cancel_valid,
            vtypes.OrList(self.cancel_side == 1, self.cancel_side == 2)))
        cancel_out.assign(_and(
            self.cancel_valid, self.cancel_side == 2))

        cancel_left_index = _first_match(
            self.left_mem_valid, self.left_mem_tag, self.cancel_tag, depth)
        cancel_right_index = _first_match(
            self.right_mem_valid, self.right_mem_tag, self.cancel_tag, depth)
        cancel_left_hit = _and(cancel_left, _or(*[
            _and(self.left_mem_valid[i], self.left_mem_tag[i] == self.cancel_tag)
            for i in range(depth)]))
        cancel_right_hit = _and(cancel_right, _or(*[
            _and(self.right_mem_valid[i], self.right_mem_tag[i] == self.cancel_tag)
            for i in range(depth)]))

        out_tag_read = _read_array(
            self.out_mem_tag, self.out_head, output_depth)
        out_left_data_read = _read_array(
            self.out_mem_left_data, self.out_head, output_depth)
        out_right_data_read = _read_array(
            self.out_mem_right_data, self.out_head, output_depth)

        cancel_out_hit = _and(
            cancel_out, self.out_entries > 0,
            out_tag_read == self.cancel_tag)

        pop = _and(self.out_entries > 0, self.out_ready)
        pop = _or(pop, cancel_out_hit)

        self.out_valid.assign(self.out_entries > 0)
        self.out_count.assign(self.out_entries)
        self.out_tag.assign(out_tag_read)
        self.out_left_data.assign(out_left_data_read)
        self.out_right_data.assign(out_right_data_read)
        self.out_data.assign(vtypes.Cat(
            out_left_data_read, out_right_data_read))
        seq = Seq(m, prefix + '_seq', clk, rst)

        for i in range(depth):
            seq.If(cancel_left_hit, cancel_left_index == i)(
                self.left_mem_valid[i](0))
            seq.If(cancel_right_hit, cancel_right_index == i)(
                self.right_mem_valid[i](0))
            seq.If(clear_left, matched_left_index == i)(
                self.left_mem_valid[i](0))
            seq.If(clear_right, matched_right_index == i)(
                self.right_mem_valid[i](0))

            seq.If(left_store, left_accept, left_free_index == i)(
                self.left_mem_valid[i](1),
                self.left_mem_tag[i](self.left_tag),
                self.left_mem_data[i](self.left_data))

            seq.If(right_store, right_accept, right_free_index == i)(
                self.right_mem_valid[i](1),
                self.right_mem_tag[i](self.right_tag),
                self.right_mem_data[i](self.right_data))

        for i in range(output_depth):
            seq.If(match_push, self.out_tail == i)(
                self.out_mem_tag[i](push_tag),
                self.out_mem_left_data[i](push_left_data),
                self.out_mem_right_data[i](push_right_data))

        seq.If(match_push)(
            self.out_tail((self.out_tail + 1) % output_depth))

        seq.If(pop)(self.out_head((self.out_head + 1) % output_depth))
        seq.If(match_push, vtypes.Not(pop))(
            self.out_entries(self.out_entries + 1))
        seq.If(pop, vtypes.Not(match_push))(
            self.out_entries(self.out_entries - 1))

        seq.make_always()

    def _init_model(self, tagwidth=None, depth=4):
        self.tagwidth = 8 if tagwidth is None else int(tagwidth)
        self.depth = int(depth)
        self._pending_left = []
        self._pending_right = []
        self._outputs = []
        self._last_status = None
        self._last_reject = None

    @property
    def pending_left(self):
        return list(self._pending_left)

    @property
    def pending_right(self):
        return list(self._pending_right)

    @property
    def output(self):
        if hasattr(self, '_output'):
            return self._output
        return list(self._outputs)

    @output.setter
    def output(self, value):
        self._output = value

    @property
    def outputs(self):
        return list(self._outputs)

    @property
    def occupancy(self):
        if hasattr(self, '_occupancy'):
            return self._occupancy
        return len(self._pending_left) + len(self._pending_right)

    @occupancy.setter
    def occupancy(self, value):
        self._occupancy = value

    @property
    def count(self):
        return self.occupancy

    @property
    def full(self):
        return (len(self._pending_left) >= self.depth or
                len(self._pending_right) >= self.depth)

    def _do_accept(self, tag, data, pending, other_pending, other_side):
        tag = int(tag)
        if any(item[0] == tag for item in pending):
            self._last_status = REJECTED
            self._last_reject = ('duplicate', other_side, tag, data)
            return REJECTED
        if len(pending) >= self.depth:
            self._last_status = WAITING
            return WAITING
        for index, item in enumerate(other_pending):
            if item[0] == tag:
                other_pending.pop(index)
                if other_side == 'left':
                    self._outputs.append((tag, data, item[1]))
                else:
                    self._outputs.append((tag, item[1], data))
                self._last_status = ACCEPTED
                return ACCEPTED
        pending.append((tag, data))
        self._last_status = ACCEPTED
        return ACCEPTED

    def accept_left(self, tag, data):
        return self._do_accept(tag, data, self._pending_left,
                               self._pending_right, 'right')

    def accept_right(self, tag, data):
        return self._do_accept(tag, data, self._pending_right,
                               self._pending_left, 'left')

    push_left = accept_left
    push_right = accept_right
    put_left = accept_left
    put_right = accept_right
    write_left = accept_left
    write_right = accept_right
    enqueue_left = accept_left
    enqueue_right = accept_right
    add_left = accept_left
    add_right = accept_right

    def cancel(self, tag, side='all'):
        tag = int(tag)
        removed = False
        if side in ('left', 'l', 0, None, 'all', 'any'):
            for index, item in enumerate(self._pending_left):
                if item[0] == tag:
                    self._pending_left.pop(index)
                    removed = True
                    break
        if side in ('right', 'r', 1, None, 'all', 'any'):
            for index, item in enumerate(self._pending_right):
                if item[0] == tag:
                    self._pending_right.pop(index)
                    removed = True
                    break
        if side in ('out', 'output', 2, 'all', 'any'):
            for index, item in enumerate(self._outputs):
                if item[0] == tag:
                    self._outputs.pop(index)
                    removed = True
                    break
        return removed

    def pop(self):
        if not self._outputs:
            return None
        item = self._outputs.pop(0)
        if len(item) == 2:
            return item[1]
        return item

    def dequeue(self):
        return self.pop()

    def read(self):
        return self.pop()

    def get(self):
        return self.pop()

    def peek(self):
        if not self._outputs:
            return None
        return self._outputs[0]

    def clear(self):
        self._pending_left[:] = []
        self._pending_right[:] = []
        self._outputs[:] = []


def make_tagged_join(m, name='tagged_join', clk='CLK', rst='RST',
                     tagwidth=8, datawidth=32, depth=4,
                     left_datawidth=None, right_datawidth=None,
                     output_depth=None, **kwargs):
    return TaggedJoin(m, name, clk, rst,
                      tagwidth=tagwidth, datawidth=datawidth, depth=depth,
                      left_datawidth=left_datawidth,
                      right_datawidth=right_datawidth,
                      output_depth=output_depth, **kwargs)


def mkTaggedJoin(*args, **kwargs):
    return make_tagged_join(*args, **kwargs)


def mk_tagged_join(*args, **kwargs):
    return make_tagged_join(*args, **kwargs)


TagJoin = TaggedJoin
Join = TaggedJoin
PairJoin = TaggedJoin


class TaggedJoinModel(TaggedJoin):

    def __init__(self, tagwidth=8, depth=4):
        TaggedJoin.__init__(self, None, tagwidth=tagwidth, depth=depth)
