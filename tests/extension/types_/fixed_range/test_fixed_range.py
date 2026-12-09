from __future__ import absolute_import

import random

from fractions import Fraction

from veriloggen.types import fixed_range as fr


HIGH = fr.FixedFormat(width=32, point=30, signed=True, name="high_precision")
MIDDLE = fr.FixedFormat(width=16, point=16, signed=True, name="display_range")
NARROW = fr.FixedFormat(width=8, point=6, signed=True, name="narrow_interface")


def test_positive_and_negative_one_are_not_lost_by_intermediate_range():
    positive = fr.transfer_through_formats(
        (1 << 30, HIGH), [MIDDLE, NARROW], rounding=fr.ROUND_HALF_UP,
        request_id=1,
    )
    negative = fr.transfer_through_formats(
        (-(1 << 30), HIGH), [MIDDLE, NARROW], rounding=fr.ROUND_HALF_UP,
        request_id=2,
    )

    assert positive.stages[0].raw == MIDDLE.raw_max
    assert positive.stages[0].saturated is True
    assert positive.stages[0].overflow is True
    assert positive.final.raw == 64
    assert positive.final.value == 1
    assert positive.final.sign == 1
    assert positive.final.status is fr.ConversionStatus.EXACT
    assert positive.final.saturated is False

    assert negative.stages[0].raw == MIDDLE.raw_min
    assert negative.stages[0].saturated is True
    assert negative.stages[0].underflow is True
    assert negative.final.raw == -64
    assert negative.final.value == -1
    assert negative.final.sign == -1
    assert negative.final.status is fr.ConversionStatus.EXACT
    assert negative.final.saturated is False


def test_half_steps_boundaries_and_exact_values_have_distinct_status():
    integer_format = fr.FixedFormat(width=8, point=0, signed=True)

    positive_half = fr.convert_physical(
        Fraction(1, 2), integer_format,
        rounding=fr.ROUND_HALF_UP,
    )
    negative_half = fr.convert_physical(
        Fraction(-1, 2), integer_format,
        rounding=fr.ROUND_HALF_UP,
    )
    even_half = fr.convert_physical(
        Fraction(1, 2), integer_format,
        rounding=fr.ROUND_HALF_EVEN,
    )
    exact_one = fr.convert_physical(1, integer_format)
    exact_minus_one = fr.convert_physical(-1, integer_format)

    assert positive_half.raw == 1
    assert positive_half.status is fr.ConversionStatus.ROUNDED
    assert positive_half.precision_loss is True
    assert positive_half.saturated is False
    assert negative_half.raw == -1
    assert negative_half.status is fr.ConversionStatus.ROUNDED
    assert negative_half.precision_loss is True
    assert even_half.raw == 0
    assert even_half.status is fr.ConversionStatus.ROUNDED
    assert exact_one.raw == 1 and exact_one.status is fr.ConversionStatus.EXACT
    assert exact_minus_one.raw == -1 and exact_minus_one.status is fr.ConversionStatus.EXACT

    q7 = fr.FixedFormat(width=8, point=7, signed=True)
    positive_boundary = fr.convert_physical(
        Fraction(127, 128), q7,
        rounding=fr.ROUND_HALF_UP,
    )
    positive_near_tie = fr.convert_physical(
        Fraction(253, 256), q7,
        rounding=fr.ROUND_HALF_UP,
    )
    positive_beyond = fr.convert_physical(1, q7, rounding=fr.ROUND_HALF_UP)
    negative_boundary = fr.convert_physical(-1, q7, rounding=fr.ROUND_HALF_UP)
    negative_beyond = fr.convert_physical(
        Fraction(-257, 256), q7,
        rounding=fr.ROUND_HALF_UP,
    )

    assert positive_boundary.raw == 127
    assert positive_boundary.status is fr.ConversionStatus.EXACT
    assert positive_near_tie.raw == 127
    assert positive_near_tie.status is fr.ConversionStatus.ROUNDED
    assert positive_near_tie.precision_loss is True
    assert positive_near_tie.saturated is False
    assert positive_beyond.raw == 127
    assert positive_beyond.status is fr.ConversionStatus.SATURATED_POSITIVE
    assert positive_beyond.overflow is True
    assert positive_beyond.sign == 1
    assert negative_boundary.raw == -128
    assert negative_boundary.status is fr.ConversionStatus.EXACT
    assert negative_beyond.raw == -128
    assert negative_beyond.status is fr.ConversionStatus.SATURATED_NEGATIVE
    assert negative_beyond.underflow is True
    assert negative_beyond.sign == -1


def test_display_storage_keeps_original_final_category():
    store = fr.DisplayStore()
    record = fr.SampleRecord(
        value=1 << 30, format=HIGH, rounding=fr.ROUND_HALF_UP, raw=True,
        request_id=41,
    )
    stored = store.save(record, MIDDLE, cycle=3)

    assert stored.display.saturated is True
    assert len(store) == 1
    delivered = stored.deliver(NARROW)
    assert delivered.raw == 64
    assert delivered.value == 1
    assert delivered.status is fr.ConversionStatus.EXACT
    assert delivered.request_id == 41

    direct = fr.convert_raw(1 << 30, HIGH, NARROW, fr.ROUND_HALF_UP, request_id=41)
    assert delivered.raw == direct.raw
    assert delivered.status == direct.status


def test_rounding_and_result_belong_to_original_request_during_stall():
    bridge = fr.FixedRangeBridge(
        source_format=fr.FixedFormat(width=32, point=0, signed=True),
        target_format=fr.FixedFormat(width=8, point=0, signed=True),
        rounding=fr.ROUND_HALF_UP,
        input_is_raw=False,
    )
    half = Fraction(1, 2)

    first = bridge.tick(in_valid=True, in_value=half, out_ready=False)
    assert first.accepted.request_id == 1
    assert first.output.raw == 1
    assert first.output.rounding is fr.RoundingMode.ROUND_HALF_UP
    assert first.input_ready is False

    bridge.configure(rounding=fr.ROUND_HALF_EVEN)
    stalled = bridge.tick(in_valid=True, in_value=half, out_ready=False)
    assert stalled.stalled is True
    assert stalled.accepted is None
    assert stalled.output.request_id == 1
    assert stalled.output.raw == 1
    assert stalled.output.rounding is fr.RoundingMode.ROUND_HALF_UP

    consumed = bridge.tick(in_valid=False, out_ready=True)
    assert consumed.consumed.request_id == 1
    assert consumed.consumed.rounding is fr.RoundingMode.ROUND_HALF_UP
    assert consumed.output_valid is False

    second = bridge.tick(in_valid=True, in_value=half, out_ready=True)
    assert second.accepted.request_id == 2
    assert second.accepted.raw == 0
    assert second.accepted.rounding is fr.RoundingMode.ROUND_HALF_EVEN


def test_normal_stream_accepts_one_record_per_cycle_in_order():
    bridge = fr.FixedRangeBridge(
        source_format=fr.FixedFormat(width=16, point=0, signed=True),
        target_format=fr.FixedFormat(width=16, point=0, signed=True),
        rounding=fr.ROUND_DOWN,
        input_is_raw=True,
    )
    values = [0, 1, 2, 3, 4]
    results = bridge.run(values)

    assert [result.raw for result in results] == values
    assert [result.request_id for result in results] == [1, 2, 3, 4, 5]
    assert len(bridge.accepted) == len(values)
    assert bridge.cycle == len(values) + 1


def test_backpressure_schedule_preserves_order():
    bridge = fr.FixedRangeBridge(
        source_format=fr.FixedFormat(width=16, point=0, signed=False),
        target_format=fr.FixedFormat(width=8, point=0, signed=False),
        rounding=fr.ROUND_DOWN,
        input_is_raw=True,
    )
    ready_schedule = [False, False, True, True, False, True, True, True]
    results = bridge.run([10, 20, 30], out_ready=ready_schedule)
    assert [result.raw for result in results] == [10, 20, 30]


def test_trace_always_converts_from_original_precision():
    rng = random.Random(76132)
    source = fr.FixedFormat(width=32, point=rng.choice([0, 4, 8, 16, 24]), signed=True)
    formats = [
        fr.FixedFormat(width=rng.choice([8, 12, 16]), point=rng.choice([0, 2, 6, 12]), signed=True),
        fr.FixedFormat(width=rng.choice([8, 16]), point=rng.choice([0, 3, 6]), signed=True),
    ]
    modes = [fr.ROUND_HALF_UP, fr.ROUND_HALF_EVEN, fr.ROUND_DOWN, fr.ROUND_FLOOR]

    for _ in range(200):
        raw = rng.randint(-(1 << 20), 1 << 20)
        mode = rng.choice(modes)
        trace = fr.transfer_through_formats((raw, source), formats, rounding=mode)
        direct = fr.convert_raw(raw, source, formats[-1], mode)
        assert trace.final.raw == direct.raw
        assert trace.final.status == direct.status
        assert trace.final.rounding is fr.normalize_rounding(mode)


def test_naive_sequential_rounding_can_double_round_but_trace_is_direct():
    high = fr.FixedFormat(width=32, point=2, signed=True)
    middle = fr.FixedFormat(width=16, point=1, signed=True)
    narrow = fr.FixedFormat(width=8, point=0, signed=True)
    source_raw = 1

    direct = fr.convert_raw(source_raw, high, narrow, fr.ROUND_HALF_UP)
    middle_result = fr.convert_raw(source_raw, high, middle, fr.ROUND_HALF_UP)
    naive_final = fr.convert_raw(middle_result.raw, middle, narrow, fr.ROUND_HALF_UP)
    trace = fr.transfer_through_formats(
        (source_raw, high), [middle, narrow], rounding=fr.ROUND_HALF_UP,
    )

    assert direct.raw == 0
    assert middle_result.raw == 1
    assert naive_final.raw == 1
    assert trace.final.raw == direct.raw == 0


def test_width_point_facade_and_rounding_keyword():
    converter = fr.FixedPointRangeConverter(
        source_width=32,
        source_point=30,
        middle_width=16,
        middle_point=16,
        target_width=8,
        target_point=6,
        rounding=fr.ROUND_HALF_UP,
    )
    result = converter.convert(1 << 30)
    assert result.raw == 64
    assert result.value == 1

    by_keyword = fr.convert_fixed(
        Fraction(1, 2),
        fr.FixedFormat(8, 0),
        rounding_mode=fr.ROUND_HALF_EVEN,
    )
    assert by_keyword.raw == 0

    tick = converter.tick(
        in_valid=True,
        in_value=-(1 << 30),
        out_ready=True,
        rounding_mode=fr.ROUND_HALF_UP,
    )
    assert tick.accepted.raw == -64
    assert tick.accepted.status is fr.ConversionStatus.EXACT
