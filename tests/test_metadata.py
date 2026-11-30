import re
from unittest.mock import patch

import pytest

from multidict import MultiDict

from grpclib import metadata as metadata_module
from grpclib.metadata import Deadline
from grpclib.metadata import encode_timeout, decode_timeout
from grpclib.metadata import encode_metadata, decode_metadata
from grpclib.metadata import encode_grpc_message, decode_grpc_message
from grpclib.metadata import _MAX_TIMEOUT_VALUE, _UNITS


@pytest.mark.parametrize('value, expected', [
    # the finest legal unit able to represent the value is always picked,
    # and the quantized value never exceeds the given budget
    (100, '100000m'),
    (15, '15000000u'),
    (7, '7000000u'),
    (0.02, '20000000n'),
    (0.001, '1000000n'),
    (0.00002, '20000n'),
    (0.000001, '999n'),  # float division yields 999.999..., rounded down
    (0.00000002, '20n'),
])
def test_encode_timeout(value, expected):
    assert encode_timeout(value) == expected


@pytest.mark.parametrize('value', [
    # requested cases
    10.0001,
    11.75,
    10 ** 8,
    # values just over each unit's eight-digit representable range, which
    # forces a switch to the next coarser unit
    100000000 * 10 ** -9,
    100000000 * 10 ** -6,
    100000000 * 10 ** -3,
    100000000,
    # values exactly at each unit's representable limit
    99999999 * 10 ** -9,
    99999999 * 10 ** -6,
    99999999 * 10 ** -3,
    99999999,
    # sub-nanosecond and zero budgets
    0,
    0.5 * 10 ** -9,
    0.999 * 10 ** -9,
    # values beyond anything the wire format can express
    99999999 * 3600,
    10 ** 12,
])
def test_encode_timeout_wire_format(value):
    encoded = encode_timeout(value)

    # every produced value is recognized by the existing decoder
    decoded = decode_timeout(encoded)

    match = re.fullmatch(r'(\d+)([HMSmun])', encoded)
    assert match is not None
    number, unit = match.groups()

    # the numeric part uses at most eight digits
    assert len(number) <= 8
    assert int(number) <= _MAX_TIMEOUT_VALUE

    unit_seconds = _UNITS[unit]
    if value >= _MAX_TIMEOUT_VALUE * 3600:
        # values beyond the wire format upper bound use the representable
        # upper bound
        assert encoded == '{}{}'.format(_MAX_TIMEOUT_VALUE, 'H')
        assert decoded == _MAX_TIMEOUT_VALUE * 3600
    elif value < 10 ** -9:
        # a non-negative value below one nanosecond is encoded as zero
        assert int(number) == 0
        assert unit == 'n'
        assert decoded == 0
    else:
        # the quantized value must not exceed the current budget ...
        assert decoded <= value
        # ... and the rounding error stays below one selected unit
        assert value - decoded < unit_seconds
        # the next finer unit would not fit into eight digits, otherwise a
        # finer unit had to be selected
        units = tuple(_UNITS)
        finer_units = units[units.index(unit) + 1:]
        for finer_unit in finer_units:
            assert int(value / _UNITS[finer_unit]) > _MAX_TIMEOUT_VALUE


def test_encode_timeout_negative_is_zero():
    # time_remaining() is non-negative, but the encoder must stay safe on
    # its own
    assert encode_timeout(-1) == '0n'


class _FakeClock:
    """Controllable replacement for the monotonic clock used by Deadline"""

    def __init__(self, current: float = 0.0) -> None:
        self.current = current

    def monotonic(self) -> float:
        return self.current


@pytest.mark.parametrize('budget, elapsed, expected', [
    (10.0001, 0, '10000100u'),
    (10.0001, 0.0001, '10000000u'),
    (11.75, 0, '11750000u'),
    (11.75, 1.75, '10000000u'),
    (10 ** 8, 0, '1666666M'),
])
def test_deadline_remaining_uses_controllable_clock(budget, elapsed, expected):
    clock = _FakeClock()
    with patch.object(metadata_module, 'time') as fake_time:
        fake_time.monotonic.side_effect = clock.monotonic
        deadline = Deadline.from_timeout(budget)
        clock.current += elapsed
        remaining = deadline.time_remaining()
        assert encode_timeout(remaining) == expected
        # the same object still exposes the original local precision
        assert isinstance(deadline.time_remaining(), float)


@pytest.mark.parametrize('value, expected', [
    ('5H', 5 * 3600),
    ('4M', 4 * 60),
    ('3S', 3),
    ('200m', pytest.approx(0.2)),
    ('100u', pytest.approx(0.0001)),
    ('50n', pytest.approx(0.00000005)),
])
def test_decode_timeout(value, expected):
    assert decode_timeout(value) == expected


def test_deadline():
    assert Deadline.from_timeout(1) < Deadline.from_timeout(2)

    with pytest.raises(TypeError) as err:
        Deadline.from_timeout(1) < 'invalid'
    err.match('comparison is not supported between instances '
              'of \'Deadline\' and \'str\'')

    assert Deadline(_timestamp=1) == Deadline(_timestamp=1)

    assert Deadline.from_timeout(1) != 'invalid'


@pytest.mark.parametrize('value, output', [
    ('а^2+б^2=ц^2', '%D0%B0^2+%D0%B1^2=%D1%86^2'),
])
def test_grpc_message_encoding(value, output):
    assert encode_grpc_message(value) == output
    encode_grpc_message(value).encode('ascii')
    assert decode_grpc_message(output) == value


def test_grpc_message_decode_safe():
    # 0xFF is invalid byte in utf-8:
    # https://www.cl.cam.ac.uk/~mgk25/ucs/examples/UTF-8-test.txt
    assert (decode_grpc_message('%FF^2+%FF^2=%FF^2')
            == '\ufffd^2+\ufffd^2=\ufffd^2')


@pytest.mark.parametrize('value, output', [
    ({'regular': 'value'}, [('regular', 'value')]),  # dict-like
    ([('regular', 'value')], [('regular', 'value')]),  # list of pairs
    ({'binary-bin': b'value'}, [('binary-bin', 'dmFsdWU')])
])
def test_encode_metadata(value, output):
    assert encode_metadata(value) == output


def test_encode_metadata_errors():
    with pytest.raises(TypeError) as e1:
        encode_metadata({'regular': b'invalid'})
    e1.match('Invalid metadata value type, str expected')

    with pytest.raises(TypeError) as e2:
        encode_metadata({'binary-bin': 'invalid'})
    e2.match('Invalid metadata value type, bytes expected')


@pytest.mark.parametrize('key', [
    'grpc-internal',
    'Upper-Case',
    'invalid~character',
    ' spaces ',
    'new-line\n',
])
def test_encode_metadata_invalid_key(key):
    with pytest.raises(ValueError) as err:
        encode_metadata({key: 'anything'})
    err.match('Invalid metadata key')


@pytest.mark.parametrize('value', [
    'new-line\n',
])
def test_encode_metadata_invalid_value(value):
    with pytest.raises(ValueError) as err:
        encode_metadata({'foo': value})
    err.match('Invalid metadata value')


def test_decode_metadata_empty():
    metadata = decode_metadata([
        (':method', 'POST'),
        ('te', 'trailers'),
        ('content-type', 'application/grpc'),
        ('user-agent', 'Test'),
        ('grpc-timeout', '100m'),
    ])
    assert metadata == MultiDict()


@pytest.mark.parametrize('key, value, expected', [
    ('regular', 'value', 'value'),
    ('binary-bin', 'dmFsdWU', b'value'),
])
def test_decode_metadata_regular(key, value, expected):
    metadata = decode_metadata([
        (':method', 'POST'),
        ('te', 'trailers'),
        ('content-type', 'application/grpc'),
        ('user-agent', 'Test'),
        ('grpc-timeout', '100m'),
        (key, value),
    ])
    assert metadata == MultiDict({key: expected})
    assert type(metadata[key]) is type(expected)
