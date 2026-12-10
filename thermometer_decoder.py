"""Convenience entry point for the evidence-based thermometer decoder."""

from thermometer_level_decoder import (
    DIAG_GAP_CORRECTED,
    DIAG_ISOLATED_HIGH_CORRECTED,
    DIAG_LEGAL_FULL,
    DIAG_LEGAL_THERMOMETER,
    DIAG_LEGAL_ZERO,
    DIAG_UNCERTAIN_ADJACENT_GAP,
    DIAG_UNCERTAIN_COMPLEX,
    DIAG_UNCERTAIN_DUAL,
    PIPELINE_LATENCY,
    STATUS_CORRECTED,
    STATUS_OK,
    STATUS_UNCERTAIN,
    WIDTH_MAX,
    WIDTH_MIN,
    DecodeResult,
    Diagnostic,
    Status,
    ThermometerDecoder,
    ThermometerLevelDecoder,
    ThermometerLevelDecoderPipeline,
    classify_thermometer,
    convert_design,
    reverse_bits,
    thermometer_classifier,
)


__all__ = [
    "DIAG_GAP_CORRECTED",
    "DIAG_ISOLATED_HIGH_CORRECTED",
    "DIAG_LEGAL_FULL",
    "DIAG_LEGAL_THERMOMETER",
    "DIAG_LEGAL_ZERO",
    "DIAG_UNCERTAIN_ADJACENT_GAP",
    "DIAG_UNCERTAIN_COMPLEX",
    "DIAG_UNCERTAIN_DUAL",
    "PIPELINE_LATENCY",
    "STATUS_CORRECTED",
    "STATUS_OK",
    "STATUS_UNCERTAIN",
    "WIDTH_MAX",
    "WIDTH_MIN",
    "DecodeResult",
    "Diagnostic",
    "Status",
    "ThermometerDecoder",
    "ThermometerLevelDecoder",
    "ThermometerLevelDecoderPipeline",
    "classify_thermometer",
    "convert_design",
    "decode",
    "reverse_bits",
    "thermometer_classifier",
]


def decode(bits: int, width: int = 8, bit_order: str = "lsb_first") -> DecodeResult:
    """Decode one comparator vector using the documented evidence policy."""
    return classify_thermometer(bits, width=width, bit_order=bit_order)
