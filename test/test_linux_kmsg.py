from types import SimpleNamespace

import pytest

from volatility3.framework import exceptions, renderers
from volatility3.plugins.linux.kmsg import (
    ABCKmsg,
    DescStateEnum,
    Kmsg,
    Kmsg_5_10_to_,
    KmsgRecord,
    TextResult,
    _read_byte_range,
    decode_state_var,
    read_text_block,
)


class SparseLayer:
    """A tiny byte layer with whole missing pages."""

    def __init__(self, pages):
        self.pages = pages

    def _page(self, address):
        return self.pages.get(address - address % 0x1000)

    def is_valid(self, offset, length=1):
        end = offset + length
        position = offset
        while position < end:
            page = self._page(position)
            if page is None:
                return False
            next_page = (position // 0x1000 + 1) * 0x1000
            position = min(next_page, end)
        return True

    def read(self, offset, length, pad=False):
        if not self.is_valid(offset, length):
            raise exceptions.InvalidAddressException("fake", offset)
        result = bytearray()
        position = offset
        end = offset + length
        while position < end:
            page = self._page(position)
            page_offset = position % 0x1000
            chunk = min(0x1000 - page_offset, end - position)
            result.extend(page[page_offset : page_offset + chunk])
            position += chunk
        return bytes(result)


def test_decode_state_var():
    ident, state = decode_state_var((DescStateEnum.desc_finalized.value << 62) | 7, 64)
    assert ident == 7
    assert state is DescStateEnum.desc_finalized


def test_text_block_wraps_at_ring_boundary():
    pages = {0x10000: bytearray(0x1000)}
    pages[0x10000][0xFFC:0x1000] = b"ABCD"
    pages[0x10000][0:4] = b"EFGH"
    layer = SparseLayer(pages)

    result = read_text_block(
        layer,
        data_addr=0x10000,
        ring_size=0x1000,
        begin_lpos=0xFF4,
        next_lpos=4,
        id_size=8,
        text_len=8,
    )

    assert result.complete
    assert result.text == "ABCDEFGH"


def test_missing_page_preserves_neighbors():
    pages = {
        0x10000: b"A" * 0x1000,
        0x12000: b"C" * 0x1000,
    }
    layer = SparseLayer(pages)

    result = _read_byte_range(layer, 0x10000, 0x3000)

    assert not result.complete
    assert result.text.startswith("A" * 0x1000)
    assert "<GAP:unreadable" in result.text
    assert result.text.endswith("C" * 0x1000)
    assert len(result.gaps) == 1
    assert result.gaps[0] == (0x11000, 0x12000)


class AtomicLong:
    def __init__(self, counter):
        self.counter = counter


class FakeDesc:
    def __init__(self, state, ident):
        self.state_var = AtomicLong((state.value << 62) | ident)
        self.text_blk_lpos = SimpleNamespace(begin=0, next=0)


class RacingDesc(FakeDesc):
    def __init__(self, states, ident):
        counters = [(state.value << 62) | ident for state in states]
        self.state_var = SequenceAtomic(counters)
        self.text_blk_lpos = SimpleNamespace(begin=0, next=0)


class SequenceAtomic:
    def __init__(self, counters):
        self.counters = counters
        self.index = 0

    @property
    def counter(self):
        value = self.counters[min(self.index, len(self.counters) - 1)]
        self.index += 1
        return value


class FakeInfo:
    def __init__(self, seq):
        self.seq = seq
        self.ts_nsec = seq * 1000
        self.facility = 0
        self.level = 6
        self.text_len = 8
        self.caller_id = 0x80000001
        self.dev_info = SimpleNamespace(subsystem=b"", device=b"")

    def has_member(self, name):
        return name == "caller_id"


class FakeArray:
    def __init__(self, values):
        self.values = values

    def __getitem__(self, index):
        return self.values[index]


class FakeRing:
    def __init__(self, head, tail, count_bits):
        self.count_bits = count_bits
        self.head_id = AtomicLong(head)
        self.tail_id = AtomicLong(tail)
        self.descs = 0
        self.infos = 0


class FakeRingBuffer:
    def __init__(self, ring):
        self.desc_ring = ring
        self.text_data_ring = SimpleNamespace(size_bits=12, data=0x10000)


class FakePointer:
    def __init__(self, ringbuffer):
        self.ringbuffer = ringbuffer

    def dereference(self):
        return self.ringbuffer


class FakeVmlinux:
    symbol_table_name = "fake"

    def __init__(self, ringbuffer):
        self.ringbuffer = ringbuffer

    def object_from_symbol(self, name):
        assert name == "prb"
        return FakePointer(self.ringbuffer)

    def get_type(self, name):
        return SimpleNamespace(name=name)


class FakeContext:
    def __init__(self, descs, infos):
        self.descs = descs
        self.infos = infos
        self.layers = {}

    def object(self, object_type, offset, subtype, count, layer_name):
        if subtype.name == "prb_desc":
            return FakeArray(self.descs)
        return FakeArray(self.infos)


def make_reader(descs, infos, head, tail, texts):
    reader = object.__new__(Kmsg_5_10_to_)
    reader._context = FakeContext(descs, infos)
    reader._config = {}
    reader.layer_name = "fake"
    reader.long_unsigned_int_size = 8
    reader.vmlinux = FakeVmlinux(
        FakeRingBuffer(FakeRing(head=head, tail=tail, count_bits=2))
    )
    reader.get_text_result_from_data_ring = (
        lambda text_data_ring, desc, info: TextResult(texts[info.seq], True, ())
    )
    reader.get_dict_lines = lambda info: iter(())
    return reader


def test_uncommitted_and_stale_records_are_not_confirmed():
    descs = [
        FakeDesc(DescStateEnum.desc_finalized, 0),
        FakeDesc(DescStateEnum.desc_reserved, 1),
        FakeDesc(DescStateEnum.desc_finalized, 2),
        FakeDesc(DescStateEnum.desc_reusable, 3),
    ]
    infos = [FakeInfo(10), FakeInfo(11), FakeInfo(12), FakeInfo(13)]
    reader = make_reader(
        descs,
        infos,
        head=3,
        tail=0,
        texts={10: "same body", 11: "uncommitted body", 12: "same body"},
    )

    records = list(reader.run_records())

    confirmed = [record for record in records if record.status == "confirmed"]
    assert [record.seq for record in confirmed] == [10, 12]
    assert [record.line for record in confirmed] == ["same body", "same body"]
    assert not any("uncommitted body" in record.line for record in records)


def test_stale_slot_id_is_a_gap():
    descs = [
        FakeDesc(DescStateEnum.desc_finalized, 0),
        FakeDesc(DescStateEnum.desc_reusable, 1),
        FakeDesc(DescStateEnum.desc_reusable, 2),
        FakeDesc(DescStateEnum.desc_reusable, 3),
    ]
    infos = [FakeInfo(10), FakeInfo(11), FakeInfo(12), FakeInfo(13)]
    reader = make_reader(
        descs,
        infos,
        head=5,
        tail=4,
        texts={10: "stale body", 40: "current body"},
    )

    records = list(reader.run_records())

    assert not any(record.status == "confirmed" for record in records)
    assert not any("stale body" in record.line for record in records)
    assert any("stale slot id 0" in record.line for record in records)


def test_descriptor_reused_during_read_is_not_confirmed():
    descs = [
        RacingDesc(
            [DescStateEnum.desc_committed, DescStateEnum.desc_reserved], 0
        ),
        FakeDesc(DescStateEnum.desc_reusable, 1),
        FakeDesc(DescStateEnum.desc_reusable, 2),
        FakeDesc(DescStateEnum.desc_reusable, 3),
    ]
    infos = [FakeInfo(10), FakeInfo(11), FakeInfo(12), FakeInfo(13)]
    reader = make_reader(
        descs,
        infos,
        head=1,
        tail=0,
        texts={10: "racing body"},
    )

    records = list(reader.run_records())

    assert not any(record.status == "confirmed" for record in records)
    assert not any("racing body" in record.line for record in records)
    assert any("not confirmed at snapshot time" in record.line for record in records)


def test_tail_keeps_last_confirmed_records(monkeypatch):
    records = [
        KmsgRecord(
            "kern",
            "info",
            str(index),
            "CPU(0)",
            f"body {index}",
            seq=index,
            descriptor_id=index,
        )
        for index in range(1, 6)
    ]
    records.insert(
        4,
        KmsgRecord(
            "unknown",
            "unknown",
            "-",
            None,
            "<GAP:descriptor 4 is reserved (not committed)>",
            descriptor_id=4,
            state="reserved",
            status="unconfirmed",
        ),
    )
    monkeypatch.setattr(
        ABCKmsg,
        "run_all_records",
        classmethod(lambda cls, context, config: iter(records)),
    )

    class DummyPlugin:
        config = {"tail": 2, "legacy": False}
        context = None
        _tail_count = Kmsg._tail_count

    rows = list(Kmsg._generator(DummyPlugin()))

    assert [row[1][0] for row in rows] == [4, 5]
    grid = renderers.TreeGrid(
        [
            ("seq", int),
            ("facility", str),
            ("level", str),
            ("timestamp", str),
            ("caller", str),
            ("state", str),
            ("status", str),
            ("line", str),
        ],
        iter(rows),
    )
    grid.populate()
    assert len(grid.children(None)) == 2
