"""Evidence-based thermometer comparator level decoder.

The comparator vector is ordered from the lowest threshold at bit 0 to the
highest threshold at bit ``width - 1``.  A legal level ``L`` is therefore
``(1 << L) - 1`` for ``0 <= L <= width``.

The module separates three outcomes:

* a legal thermometer pattern is decoded exactly;
* one isolated missing bit or one isolated high bit is corrected only when
  the shape has a single unambiguous explanation;
* patterns with two adjacent missing positions or two credible explanations
  raise the explicit uncertain state and retain the direct pop-count reading.

The top-level MyHDL block is a three-stage, valid/ready pipeline.  It accepts
one sample per cycle when the downstream is ready and never overwrites a held
output while ``out_valid`` is asserted and ``out_ready`` is low.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path

from myhdl import Signal, block, always_comb, always
from myhdl import intbv


WIDTH_MIN = 8
WIDTH_MAX = 16
PIPELINE_LATENCY = 3


class Status(IntEnum):
    OK = 0
    CORRECTED = 1
    UNCERTAIN = 2


class Diagnostic(IntEnum):
    LEGAL_ZERO = 0
    LEGAL_FULL = 1
    LEGAL_THERMOMETER = 2
    GAP_CORRECTED = 3
    ISOLATED_HIGH_CORRECTED = 4
    UNCERTAIN_ADJACENT_GAP = 5
    UNCERTAIN_DUAL_INTERPRETATION = 6
    UNCERTAIN_COMPLEX = 7


STATUS_OK = int(Status.OK)
STATUS_CORRECTED = int(Status.CORRECTED)
STATUS_UNCERTAIN = int(Status.UNCERTAIN)

DIAG_LEGAL_ZERO = int(Diagnostic.LEGAL_ZERO)
DIAG_LEGAL_FULL = int(Diagnostic.LEGAL_FULL)
DIAG_LEGAL_THERMOMETER = int(Diagnostic.LEGAL_THERMOMETER)
DIAG_GAP_CORRECTED = int(Diagnostic.GAP_CORRECTED)
DIAG_ISOLATED_HIGH_CORRECTED = int(Diagnostic.ISOLATED_HIGH_CORRECTED)
DIAG_UNCERTAIN_ADJACENT_GAP = int(Diagnostic.UNCERTAIN_ADJACENT_GAP)
DIAG_UNCERTAIN_DUAL = int(Diagnostic.UNCERTAIN_DUAL_INTERPRETATION)
DIAG_UNCERTAIN_COMPLEX = int(Diagnostic.UNCERTAIN_COMPLEX)


@dataclass(frozen=True)
class DecodeResult:
    level: int
    raw_level: int
    top_level: int
    status: int
    diagnostic: int
    fault_position: int
    candidate_a: int
    candidate_b: int
    corrected: bool
    uncertain: bool
    legal: bool

    @property
    def status_name(self) -> str:
        return Status(self.status).name

    @property
    def diagnostic_name(self) -> str:
        return Diagnostic(self.diagnostic).name


def reverse_bits(value: int, width: int) -> int:
    result = 0
    for index in range(width):
        result = (result << 1) | ((value >> index) & 1)
    return result


def _adjacent_gap_start(value: int, width: int) -> int:
    first_one = next((index for index in range(width) if ((value >> index) & 1) == 1), -1)
    one_run_count = 0
    previous = 0
    for index in range(width):
        current = (value >> index) & 1
        if current == 1 and previous == 0:
            one_run_count += 1
        previous = current
    index = 0
    while index < width:
        if ((value >> index) & 1) == 0:
            end = index
            while end < width and ((value >> end) & 1) == 0:
                end += 1
            run_length = end - index
            has_left_one = index > 0 and ((value >> (index - 1)) & 1) == 1
            has_right_one = end < width and ((value >> end) & 1) == 1
            internal_pair = (
                run_length == 2
                and has_left_one
                and has_right_one
                and first_one == 0
                and one_run_count == 2
            )
            leading_edge_pair = (
                run_length == 2
                and index == 0
                and has_right_one
                and one_run_count == 1
            )
            if internal_pair or leading_edge_pair:
                return index
            index = end
        else:
            index += 1
    return -1


def classify_thermometer(value: int, width: int = 8, bit_order: str = "lsb_first") -> DecodeResult:
    """Classify one comparator vector using the evidence rules above."""
    if not 1 <= width <= 32:
        raise ValueError("width must be between 1 and 32")
    if bit_order not in ("lsb_first", "msb_first"):
        raise ValueError("bit_order must be 'lsb_first' or 'msb_first'")

    if bit_order == "msb_first":
        value = reverse_bits(int(value), width)
    else:
        value = int(value)
    value &= (1 << width) - 1

    popcount = value.bit_count()
    last_one = max((index for index in range(width) if ((value >> index) & 1)), default=-1)
    top_level = last_one + 1 if popcount else 0

    base_level = 0
    while base_level < width and ((value >> base_level) & 1) == 1:
        base_level += 1

    adjacent_start = _adjacent_gap_start(value, width)

    no_position = width
    no_candidate = width + 1

    if popcount == base_level:
        level = base_level
        if level == 0:
            diagnostic = DIAG_LEGAL_ZERO
        elif level == width:
            diagnostic = DIAG_LEGAL_FULL
        else:
            diagnostic = DIAG_LEGAL_THERMOMETER
        return DecodeResult(
            level=level,
            raw_level=popcount,
            top_level=top_level,
            status=STATUS_OK,
            diagnostic=diagnostic,
            fault_position=no_position,
            candidate_a=no_candidate,
            candidate_b=no_candidate,
            corrected=False,
            uncertain=False,
            legal=True,
        )

    if adjacent_start >= 0:
        return DecodeResult(
            level=popcount,
            raw_level=popcount,
            top_level=top_level,
            status=STATUS_UNCERTAIN,
            diagnostic=DIAG_UNCERTAIN_ADJACENT_GAP,
            fault_position=adjacent_start,
            candidate_a=last_one + 1,
            candidate_b=base_level,
            corrected=False,
            uncertain=True,
            legal=False,
        )

    dual_shape = (
        last_one >= 1
        and popcount == last_one
        and ((value >> (last_one - 1)) & 1) == 0
    )
    if dual_shape:
        return DecodeResult(
            level=popcount,
            raw_level=popcount,
            top_level=top_level,
            status=STATUS_UNCERTAIN,
            diagnostic=DIAG_UNCERTAIN_DUAL,
            fault_position=last_one - 1,
            candidate_a=base_level,
            candidate_b=last_one + 1,
            corrected=False,
            uncertain=True,
            legal=False,
        )

    internal_zero_positions = [
        index for index in range(last_one + 1) if ((value >> index) & 1) == 0
    ]
    if len(internal_zero_positions) == 1:
        gap_position = internal_zero_positions[0]
        if last_one - gap_position >= 2:
            corrected_level = last_one + 1
            return DecodeResult(
                level=corrected_level,
                raw_level=popcount,
                top_level=top_level,
                status=STATUS_CORRECTED,
                diagnostic=DIAG_GAP_CORRECTED,
                fault_position=gap_position,
                candidate_a=corrected_level,
                candidate_b=no_candidate,
                corrected=True,
                uncertain=False,
                legal=False,
            )

    above_prefix_ones = [
        index for index in range(base_level, width) if ((value >> index) & 1) == 1
    ]
    if len(above_prefix_ones) == 1:
        high_position = above_prefix_ones[0]
        if high_position - base_level >= 3:
            return DecodeResult(
                level=base_level,
                raw_level=popcount,
                top_level=top_level,
                status=STATUS_CORRECTED,
                diagnostic=DIAG_ISOLATED_HIGH_CORRECTED,
                fault_position=high_position,
                candidate_a=base_level,
                candidate_b=no_candidate,
                corrected=True,
                uncertain=False,
                legal=False,
            )

    return DecodeResult(
        level=popcount,
        raw_level=popcount,
        top_level=top_level,
        status=STATUS_UNCERTAIN,
        diagnostic=DIAG_UNCERTAIN_COMPLEX,
        fault_position=no_position,
        candidate_a=no_candidate,
        candidate_b=no_candidate,
        corrected=False,
        uncertain=True,
        legal=False,
    )


@block
def thermometer_classifier(
    width,
    bits,
    level,
    raw_level,
    top_level,
    status,
    diagnostic,
    fault_position,
    candidate_a,
    candidate_b,
    corrected,
    uncertain,
    legal,
):
    """Combinational shape classifier; all outputs are assigned."""
    no_position = width
    no_candidate = width + 1

    @always_comb
    def classify():
        popcount = 0
        last_one = -1
        first_one = width
        one_run_count = 0
        base_level = 0
        for index in range(width):
            if bits[index]:
                popcount += 1
                last_one = index
                if first_one == width:
                    first_one = index
                if index == 0 or not bits[index - 1]:
                    one_run_count += 1
                if index == base_level:
                    base_level += 1

        top_value = last_one + 1

        adjacent_start = -1
        for pair_start in range(width - 1):
            if not bits[pair_start] and not bits[pair_start + 1]:
                internal_pair = (
                    pair_start > 0
                    and pair_start + 2 < width
                    and bits[pair_start - 1]
                    and bits[pair_start + 2]
                    and first_one == 0
                    and one_run_count == 2
                )
                leading_edge_pair = (
                    pair_start == 0
                    and pair_start + 2 < width
                    and bits[2]
                    and one_run_count == 1
                )
                if internal_pair or leading_edge_pair:
                    adjacent_start = pair_start

        gap_position = width
        for index in range(width):
            if index <= last_one and not bits[index]:
                gap_position = index

        above_prefix_count = 0
        high_position = width
        for index in range(width):
            if index >= base_level and bits[index]:
                above_prefix_count += 1
                high_position = index

        internal_zero_count = last_one + 1 - popcount
        dual_shape = (
            last_one >= 1
            and popcount == last_one
            and not bits[last_one - 1]
        )
        gap_shape = (
            internal_zero_count == 1
            and last_one - gap_position >= 2
        )
        stray_shape = (
            above_prefix_count == 1
            and high_position - base_level >= 3
        )

        out_level = 0
        out_raw_level = popcount
        out_top_level = top_value
        out_status = STATUS_OK
        out_diagnostic = DIAG_LEGAL_ZERO
        out_fault_position = no_position
        out_candidate_a = no_candidate
        out_candidate_b = no_candidate
        out_corrected = False
        out_uncertain = False
        out_legal = False

        if popcount == base_level:
            out_level = base_level
            out_legal = True
            if base_level == 0:
                out_diagnostic = DIAG_LEGAL_ZERO
            elif base_level == width:
                out_diagnostic = DIAG_LEGAL_FULL
            else:
                out_diagnostic = DIAG_LEGAL_THERMOMETER
        elif adjacent_start >= 0:
            out_level = popcount
            out_status = STATUS_UNCERTAIN
            out_diagnostic = DIAG_UNCERTAIN_ADJACENT_GAP
            out_fault_position = adjacent_start
            out_uncertain = True
            out_candidate_a = last_one + 1
            out_candidate_b = base_level
        elif dual_shape:
            out_level = popcount
            out_status = STATUS_UNCERTAIN
            out_diagnostic = DIAG_UNCERTAIN_DUAL
            out_fault_position = last_one - 1
            out_candidate_a = base_level
            out_candidate_b = last_one + 1
            out_uncertain = True
        elif gap_shape:
            out_level = last_one + 1
            out_status = STATUS_CORRECTED
            out_diagnostic = DIAG_GAP_CORRECTED
            out_fault_position = gap_position
            out_candidate_a = last_one + 1
            out_corrected = True
        elif stray_shape:
            out_level = base_level
            out_status = STATUS_CORRECTED
            out_diagnostic = DIAG_ISOLATED_HIGH_CORRECTED
            out_fault_position = high_position
            out_candidate_a = base_level
            out_corrected = True
        else:
            out_level = popcount
            out_status = STATUS_UNCERTAIN
            out_diagnostic = DIAG_UNCERTAIN_COMPLEX
            out_uncertain = True

        level.next = out_level
        raw_level.next = out_raw_level
        top_level.next = out_top_level
        status.next = out_status
        diagnostic.next = out_diagnostic
        fault_position.next = out_fault_position
        candidate_a.next = out_candidate_a
        candidate_b.next = out_candidate_b
        corrected.next = out_corrected
        uncertain.next = out_uncertain
        legal.next = out_legal

    return classify


@block
def ThermometerLevelDecoder(
    width,
    clk,
    reset,
    in_valid,
    in_ready,
    bits,
    out_valid,
    out_ready,
    level,
    raw_level,
    top_level,
    status,
    diagnostic,
    fault_position,
    candidate_a,
    candidate_b,
    corrected,
    uncertain,
    legal,
):
    """Three-cycle throughput-one decoder with output backpressure."""
    level_width = (width + 1).bit_length()
    position_width = max(4, width.bit_length())

    input_bits = Signal(intbv(0)[width:])
    input_valid = Signal(bool(0))
    middle_valid = Signal(bool(0))

    decode_level = Signal(intbv(0)[level_width:])
    decode_raw_level = Signal(intbv(0)[level_width:])
    decode_top_level = Signal(intbv(0)[level_width:])
    decode_status = Signal(intbv(0)[3:])
    decode_diagnostic = Signal(intbv(0)[4:])
    decode_fault_position = Signal(intbv(0)[position_width:])
    decode_candidate_a = Signal(intbv(0)[level_width:])
    decode_candidate_b = Signal(intbv(0)[level_width:])
    decode_corrected = Signal(bool(0))
    decode_uncertain = Signal(bool(0))
    decode_legal = Signal(bool(0))

    middle_level = Signal(intbv(0)[level_width:])
    middle_raw_level = Signal(intbv(0)[level_width:])
    middle_top_level = Signal(intbv(0)[level_width:])
    middle_status = Signal(intbv(0)[3:])
    middle_diagnostic = Signal(intbv(0)[4:])
    middle_fault_position = Signal(intbv(0)[position_width:])
    middle_candidate_a = Signal(intbv(0)[level_width:])
    middle_candidate_b = Signal(intbv(0)[level_width:])
    middle_corrected = Signal(bool(0))
    middle_uncertain = Signal(bool(0))
    middle_legal = Signal(bool(0))

    classifier = thermometer_classifier(
        width,
        input_bits,
        decode_level,
        decode_raw_level,
        decode_top_level,
        decode_status,
        decode_diagnostic,
        decode_fault_position,
        decode_candidate_a,
        decode_candidate_b,
        decode_corrected,
        decode_uncertain,
        decode_legal,
    )

    @always_comb
    def ready_control():
        in_ready.next = not (out_valid and not out_ready)

    @always(clk.posedge)
    def pipeline_registers():
        if reset:
            input_valid.next = False
            input_bits.next = 0
            middle_valid.next = False

            middle_level.next = 0
            middle_raw_level.next = 0
            middle_top_level.next = 0
            middle_status.next = STATUS_OK
            middle_diagnostic.next = DIAG_LEGAL_ZERO
            middle_fault_position.next = width
            middle_candidate_a.next = width + 1
            middle_candidate_b.next = width + 1
            middle_corrected.next = False
            middle_uncertain.next = False
            middle_legal.next = False

            out_valid.next = False
            level.next = 0
            raw_level.next = 0
            top_level.next = 0
            status.next = STATUS_OK
            diagnostic.next = DIAG_LEGAL_ZERO
            fault_position.next = width
            candidate_a.next = width + 1
            candidate_b.next = width + 1
            corrected.next = False
            uncertain.next = False
            legal.next = False
        elif out_valid and not out_ready:
            pass
        else:
            input_valid.next = in_valid and in_ready
            input_bits.next = bits

            middle_valid.next = input_valid
            middle_level.next = decode_level
            middle_raw_level.next = decode_raw_level
            middle_top_level.next = decode_top_level
            middle_status.next = decode_status
            middle_diagnostic.next = decode_diagnostic
            middle_fault_position.next = decode_fault_position
            middle_candidate_a.next = decode_candidate_a
            middle_candidate_b.next = decode_candidate_b
            middle_corrected.next = decode_corrected
            middle_uncertain.next = decode_uncertain
            middle_legal.next = decode_legal

            out_valid.next = middle_valid
            level.next = middle_level
            raw_level.next = middle_raw_level
            top_level.next = middle_top_level
            status.next = middle_status
            diagnostic.next = middle_diagnostic
            fault_position.next = middle_fault_position
            candidate_a.next = middle_candidate_a
            candidate_b.next = middle_candidate_b
            corrected.next = middle_corrected
            uncertain.next = middle_uncertain
            legal.next = middle_legal

    return classifier, ready_control, pipeline_registers


def convert_design(widths=(WIDTH_MIN, WIDTH_MAX), output_directory="build/thermometer") -> list[Path]:
    output_path = Path(output_directory)
    output_path.mkdir(parents=True, exist_ok=True)
    generated = []

    for width in widths:
        clk = Signal(bool(0))
        reset = Signal(bool(0))
        in_valid = Signal(bool(0))
        in_ready = Signal(bool(0))
        bits = Signal(intbv(0)[width:])
        out_valid = Signal(bool(0))
        out_ready = Signal(bool(0))
        level = Signal(intbv(0)[(width + 1).bit_length():])
        raw_level = Signal(intbv(0)[(width + 1).bit_length():])
        top_level = Signal(intbv(0)[(width + 1).bit_length():])
        status = Signal(intbv(0)[3:])
        diagnostic = Signal(intbv(0)[4:])
        fault_position = Signal(intbv(0)[max(4, width.bit_length()):])
        candidate_a = Signal(intbv(0)[(width + 1).bit_length():])
        candidate_b = Signal(intbv(0)[(width + 1).bit_length():])
        corrected = Signal(bool(0))
        uncertain = Signal(bool(0))
        legal = Signal(bool(0))

        design = ThermometerLevelDecoder(
            width,
            clk,
            reset,
            in_valid,
            in_ready,
            bits,
            out_valid,
            out_ready,
            level,
            raw_level,
            top_level,
            status,
            diagnostic,
            fault_position,
            candidate_a,
            candidate_b,
            corrected,
            uncertain,
            legal,
        )
        design.convert(
            hdl="Verilog",
            path=str(output_path),
            name=f"thermometer_level_decoder_w{width}",
            testbench=False,
        )
        generated.append(output_path / f"thermometer_level_decoder_w{width}.v")
    return generated


ThermometerDecoder = ThermometerLevelDecoder
ThermometerLevelDecoderPipeline = ThermometerLevelDecoder
decode_thermometer = classify_thermometer
decode_thermometer_level = classify_thermometer


if __name__ == "__main__":
    for path in convert_design():
        print(path)
