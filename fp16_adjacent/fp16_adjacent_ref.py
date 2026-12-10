"""Golden model and exhaustive vector generator for fp16_adjacent.

The hardware walks IEEE-754 binary16 encodings through a contiguous rank
order.  Unlike a purely numeric successor function, this order keeps the two
signed-zero encodings as separate adjacent nodes.  NaNs are unordered and
infinity is an endpoint.
"""

from __future__ import annotations

import argparse
import struct
from pathlib import Path


STATUS_OK = 0
STATUS_AT_END = 1
STATUS_UNORDERED = 2

DIR_DOWN = 0
DIR_UP = 1


def decode_fp16(code: int) -> float:
    return struct.unpack("<e", struct.pack("<H", code & 0xFFFF))[0]


def adjacent(code: int, direction: int) -> tuple[int, int]:
    """Return ``(next_code, status)`` for one binary16 encoding and direction."""
    code &= 0xFFFF
    up = bool(direction)

    sign = (code >> 15) & 1
    exponent = (code >> 10) & 0x1F
    fraction_nonzero = bool(code & 0x03FF)

    if exponent == 0x1F and fraction_nonzero:
        return code, STATUS_UNORDERED

    if sign:
        rank = 0xFFFF - code
    else:
        rank = 0x8000 + code

    is_infinity = exponent == 0x1F and not fraction_nonzero
    outward = is_infinity and ((up and sign == 0) or ((not up) and sign == 1))
    if outward:
        return code, STATUS_AT_END

    next_rank = rank + 1 if up else rank - 1
    if next_rank >= 0x8000:
        next_code = next_rank - 0x8000
    else:
        next_code = 0xFFFF - next_rank

    return next_code & 0xFFFF, STATUS_OK


def ordered_codes() -> list[int]:
    """All comparable encodings in increasing rank order."""
    codes: list[int] = []
    for rank in range(0x03FF, 0xFC01):
        if rank >= 0x8000:
            codes.append(rank - 0x8000)
        else:
            codes.append(0xFFFF - rank)
    return codes


def edge_cases() -> list[tuple[int, int, int, int, str]]:
    cases = [
        (0x0000, DIR_UP, 0x0001, STATUS_OK, "+0 up -> +min subnormal"),
        (0x0000, DIR_DOWN, 0x8000, STATUS_OK, "+0 down -> -0"),
        (0x8000, DIR_UP, 0x0000, STATUS_OK, "-0 up -> +0"),
        (0x8000, DIR_DOWN, 0x8001, STATUS_OK, "-0 down -> -min subnormal"),
        (0x0001, DIR_DOWN, 0x0000, STATUS_OK, "+min subnormal down -> +0"),
        (0x8001, DIR_UP, 0x8000, STATUS_OK, "-min subnormal up -> -0"),
        (0x03FF, DIR_UP, 0x0400, STATUS_OK, "max +subnormal -> min +normal"),
        (0x0400, DIR_DOWN, 0x03FF, STATUS_OK, "min +normal -> max +subnormal"),
        (0x8400, DIR_UP, 0x83FF, STATUS_OK, "min -normal up -> max -subnormal"),
        (0x83FF, DIR_DOWN, 0x8400, STATUS_OK, "max -subnormal down -> min -normal"),
        (0x8400, DIR_DOWN, 0x8401, STATUS_OK, "min -normal down -> next -normal"),
        (0x8401, DIR_UP, 0x8400, STATUS_OK, "next -normal up -> min -normal"),
        (0x7BFF, DIR_UP, 0x7C00, STATUS_OK, "max +finite -> +inf"),
        (0x7C00, DIR_DOWN, 0x7BFF, STATUS_OK, "+inf down -> max +finite"),
        (0x7C00, DIR_UP, 0x7C00, STATUS_AT_END, "+inf outward held"),
        (0xFBFF, DIR_DOWN, 0xFC00, STATUS_OK, "max -finite -> -inf"),
        (0xFC00, DIR_UP, 0xFBFF, STATUS_OK, "-inf up -> max -finite"),
        (0xFC00, DIR_DOWN, 0xFC00, STATUS_AT_END, "-inf outward held"),
        (0x7C01, DIR_UP, 0x7C01, STATUS_UNORDERED, "+qNaN payload preserved"),
        (0xFFFF, DIR_DOWN, 0xFFFF, STATUS_UNORDERED, "-NaN payload preserved"),
    ]

    for code, direction, expected_code, expected_status, _ in cases:
        actual_code, actual_status = adjacent(code, direction)
        assert (actual_code, actual_status) == (expected_code, expected_status), (
            f"edge case failed: {code:04X} dir={direction} "
            f"got {actual_code:04X}/{actual_status}, "
            f"expected {expected_code:04X}/{expected_status}"
        )

    return cases


def self_test() -> None:
    edge_cases()
    sequence = ordered_codes()
    assert len(sequence) == 63_490
    assert sequence[0] == 0xFC00
    assert sequence[-1] == 0x7C00
    assert 0x8000 in sequence and 0x0000 in sequence
    assert sequence.index(0x8000) + 1 == sequence.index(0x0000)

    for index, code in enumerate(sequence):
        if index + 1 < len(sequence):
            next_code, status = adjacent(code, DIR_UP)
            assert status == STATUS_OK
            assert next_code == sequence[index + 1], (
                f"up rank break at {code:04X}: {next_code:04X} != "
                f"{sequence[index + 1]:04X}"
            )
        else:
            next_code, status = adjacent(code, DIR_UP)
            assert (next_code, status) == (code, STATUS_AT_END)

        if index > 0:
            prev_code, status = adjacent(code, DIR_DOWN)
            assert status == STATUS_OK
            assert prev_code == sequence[index - 1], (
                f"down rank break at {code:04X}: {prev_code:04X} != "
                f"{sequence[index - 1]:04X}"
            )
        else:
            prev_code, status = adjacent(code, DIR_DOWN)
            assert (prev_code, status) == (code, STATUS_AT_END)

    nan_count = 0
    for code in range(0x10000):
        exponent = (code >> 10) & 0x1F
        if exponent == 0x1F and code & 0x03FF:
            nan_count += 1
            for direction in (DIR_DOWN, DIR_UP):
                assert adjacent(code, direction) == (code, STATUS_UNORDERED)

    assert nan_count == 2046
    print("fp16_adjacent golden self-test: PASS (131072 directed cases)")
    for code, direction, next_code, status, description in edge_cases():
        print(
            f"  {code:04X} dir={direction} -> {next_code:04X} "
            f"status={status}  ({description}; "
            f"input={decode_fp16(code):.12g}, output={decode_fp16(next_code):.12g})"
        )


def write_vectors(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="ascii", newline="\n") as stream:
        stream.write("# input_hex direction output_hex status\n")
        for code in range(0x10000):
            for direction in (DIR_DOWN, DIR_UP):
                next_code, status = adjacent(code, direction)
                stream.write(
                    f"{code:04X} {direction} {next_code:04X} {status}\n"
                )
    print(f"Wrote {path} ({2 * 0x10000} vectors)")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vectors", type=Path, help="write exhaustive SV vectors")
    parser.add_argument("--check", action="store_true", help="run golden self-test")
    args = parser.parse_args()

    if args.check or args.vectors is None:
        self_test()
    if args.vectors is not None:
        write_vectors(args.vectors)


if __name__ == "__main__":
    main()
