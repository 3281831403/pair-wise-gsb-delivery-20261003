"""Config-snapshot three-stage sensor threshold classifier.

The classifier accepts one unsigned sample per clock cycle.  A complete
threshold pair is snapshotted when the sample is accepted, so later threshold
updates cannot change the tier assigned to an already queued sample.

The half-open intervals are::

    sample < lower             -> LOW
    lower <= sample < upper    -> MIDDLE
    sample >= upper            -> HIGH

When ``lower == upper`` the middle interval is empty and the equal boundary
value is uniquely classified as HIGH.  When ``lower > upper`` the captured
configuration is invalid and the result is reported as INVALID with
``valid == 0`` and ``error == 1``.
"""

from myhdl import Signal, always, intbv

TIER_LOW = 0
TIER_MIDDLE = 1
TIER_HIGH = 2
TIER_INVALID = 3


def classify_tier(sample, lower_threshold, upper_threshold):
    """Pure Python reference model for one captured configuration."""
    if lower_threshold > upper_threshold:
        return TIER_INVALID, False, True
    if sample < lower_threshold:
        return TIER_LOW, True, False
    if sample < upper_threshold:
        return TIER_MIDDLE, True, False
    return TIER_HIGH, True, False


def sensor_tier_classifier(
    clk,
    reset,
    sample,
    sample_valid,
    lower_threshold,
    upper_threshold,
    tier,
    valid,
    error,
    result_valid,
    width=None,
):
    """Three-cycle, throughput-one sensor tier classifier.

    Ports:
        clk: rising-edge clock.
        reset: synchronous active-high reset.
        sample: unsigned measurement value.
        sample_valid: accepts ``sample`` and the current threshold pair.
        lower_threshold: first/inclusive lower boundary.
        upper_threshold: second/exclusive upper boundary.
        tier: held ``TIER_*`` code for the latest completed result.
        valid: held validity of ``tier`` (the captured pair was ordered).
        error: held configuration-error flag for the latest completed result.
        result_valid: one-cycle strobe when ``tier``/``valid``/``error``
            are updated with a completed sample.

    The data path consists only of ``width``-bit registers and comparators;
    control state is a fixed pipeline and does not decode all representable
    threshold values.
    """

    if width is None:
        width = int(sample._nrbits)

    captured_sample = Signal(intbv(0)[width:])
    captured_lower = Signal(intbv(0)[width:])
    captured_upper = Signal(intbv(0)[width:])
    captured_config_valid = Signal(bool(0))
    captured_accept = Signal(bool(0))

    decoded_tier = Signal(intbv(TIER_LOW)[2:])
    decoded_config_valid = Signal(bool(0))
    decoded_accept = Signal(bool(0))

    @always(clk.posedge)
    def pipeline():
        if reset:
            captured_accept.next = False
            captured_config_valid.next = False
            decoded_accept.next = False
            decoded_config_valid.next = False
            result_valid.next = False
            tier.next = TIER_LOW
            valid.next = False
            error.next = False
            captured_sample.next = 0
            captured_lower.next = 0
            captured_upper.next = 0
            decoded_tier.next = TIER_LOW
        else:
            result_valid.next = decoded_accept
            if decoded_accept:
                if decoded_config_valid:
                    tier.next = decoded_tier
                    valid.next = True
                    error.next = False
                else:
                    tier.next = TIER_INVALID
                    valid.next = False
                    error.next = True

            decoded_accept.next = captured_accept
            decoded_config_valid.next = captured_config_valid
            if captured_sample < captured_lower:
                decoded_tier.next = TIER_LOW
            elif captured_sample < captured_upper:
                decoded_tier.next = TIER_MIDDLE
            else:
                decoded_tier.next = TIER_HIGH

            captured_accept.next = sample_valid
            if sample_valid:
                captured_sample.next = sample
                captured_lower.next = lower_threshold
                captured_upper.next = upper_threshold
                captured_config_valid.next = (
                    lower_threshold <= upper_threshold
                )

    return pipeline
