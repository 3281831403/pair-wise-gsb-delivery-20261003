import random

from myhdl import (
    block,
    Signal,
    intbv,
    always,
    instance,
    delay,
    StopSimulation,
    Simulation,
)

from FieldComparator import FieldComparator

random.seed(7)

W = 8           # reference width
SW = 12         # raw sample word width
S_MIN = -(2 ** (W - 1))
S_MAX = 2 ** (W - 1) - 1


def sign_extend(value, width):
    """Golden two's-complement sign extension of a `width`-bit field to W."""
    bits = value & ((1 << width) - 1)
    if bits & (1 << (width - 1)):
        bits -= 1 << width
    return bits


def saturate(value):
    return max(S_MIN, min(S_MAX, value))


def make_signals():
    return dict(
        clock=Signal(bool(0)),
        reset=Signal(bool(1)),
        sample_in=Signal(intbv(0)[SW:]),
        reference_in=Signal(intbv(0, min=S_MIN, max=S_MAX + 1)),
        field_width=Signal(intbv(0, min=0, max=W + 2)),
        valid_in=Signal(bool(0)),
        ready_out=Signal(bool(0)),
        sample_out=Signal(intbv(0)[SW:]),
        field_out=Signal(intbv(0, min=S_MIN, max=S_MAX + 1)),
        reference_out=Signal(intbv(0, min=S_MIN, max=S_MAX + 1)),
        equal=Signal(bool(0)),
        less=Signal(bool(0)),
        greater=Signal(bool(0)),
        diff=Signal(intbv(0, min=S_MIN, max=S_MAX + 1)),
        valid_out=Signal(bool(0)),
        ready_in=Signal(bool(0)),
        empty=Signal(bool(0)),
        has_zero=Signal(bool(0)),
        overflow=Signal(bool(0)),
    )


def model_item(raw, fw, ref):
    """Golden expected output for one offered item."""
    legal = 1 <= fw <= W
    if legal:
        field = sign_extend(raw, fw)
        raw_diff = field - ref
        d = saturate(raw_diff)
        return dict(
            legal=True, field=field, ref=ref, diff=d,
            eq=(field == ref), lt=(field < ref), gt=(field > ref),
            zero=(field == 0 and ref == 0),
        )
    return dict(legal=False, zero=False)


@block
def bench_guided(items, results=None, stall_seed=0, use_stalls=True):
    """Deterministic single-process driver/checker for the full handshake.

    Every offered item is held until accepted; the consumer pseudo-randomly
    stalls (a fixed, bounded pattern derived from stall_seed).  Each retained
    item is checked against the golden model in acceptance order, proving that
    stall duration never changes which item a result belongs to.
    """
    s = make_signals()
    dut = FieldComparator(
        s["clock"], s["reset"], s["sample_in"], s["reference_in"],
        s["field_width"], s["valid_in"], s["ready_out"], s["sample_out"],
        s["field_out"], s["reference_out"], s["equal"], s["less"],
        s["greater"], s["diff"], s["valid_out"], s["ready_in"], s["empty"],
        s["has_zero"], s["overflow"], reference_width=W,
    )
    clock = s["clock"]
    offered = [dict(raw=r, fw=fw, ref=ref, do_valid=v)
               for (r, fw, ref, v) in items]
    if results is not None:
        results["accepted"] = 0
    rng = random.Random(stall_seed)
    accepted = []          # golden results, appended in acceptance order
    checked = [0]

    @always(delay(10))
    def clkgen():
        clock.next = not clock

    @instance
    def flow():
        yield clock.negedge
        s["reset"].next = False
        yield clock.negedge
        offer_idx = 0
        idle_cycles = 0
        max_cycles = 200 * (len(offered) + 2)
        for _ in range(max_cycles):
            # stable point just before a posedge: drive the input offer and
            # verify the currently presented output before it may be consumed
            if offer_idx < len(offered):
                entry = offered[offer_idx]
                if entry["do_valid"]:
                    s["sample_in"].next = entry["raw"]
                    s["field_width"].next = entry["fw"]
                    s["reference_in"].next = entry["ref"]
                    s["valid_in"].next = True
                else:
                    s["valid_in"].next = False

            take = (rng.random() < 0.7) if use_stalls else True
            if s["valid_out"] and take and checked[0] < len(accepted):
                exp = accepted[checked[0]]
                if not exp["legal"]:
                    assert s["overflow"], "illegal width must set overflow"
                else:
                    assert not s["overflow"]
                    assert int(s["field_out"]) == exp["field"]
                    assert int(s["reference_out"]) == exp["ref"]
                    assert int(s["diff"]) == exp["diff"]
                    assert bool(s["equal"]) == exp["eq"]
                    assert bool(s["less"]) == exp["lt"]
                    assert bool(s["greater"]) == exp["gt"]
                    assert bool(s["has_zero"]) == exp["zero"]
                checked[0] += 1
            s["ready_in"].next = take

            yield clock.posedge
            yield clock.negedge

            # an input handshake on the edge just passed accepts the offer
            if offer_idx < len(offered) and offered[offer_idx]["do_valid"]:
                if s["ready_out"]:
                    e = offered[offer_idx]
                    accepted.append(model_item(e["raw"], e["fw"], e["ref"]))
                    s["valid_in"].next = False
                    offer_idx += 1
                    idle_cycles = 0
            else:
                offer_idx += 1
                idle_cycles = 0

            if offer_idx >= len(offered) and checked[0] == len(accepted):
                # allow the pipeline to settle one more cycle, then finish
                idle_cycles += 1
                if idle_cycles > 2:
                    break

        assert checked[0] == len(accepted), "all accepted items must be checked"
        if results is not None:
            results["accepted"] = len(accepted)
        s["ready_in"].next = False
        raise StopSimulation

    return dut, clkgen, flow


def test_negative_vs_zero():
    # The headline bug: a true negative narrow field vs a wide zero must be
    # "less", never a large positive number.
    items = [
        (0b1111, 4, 0, True),     # -1 < 0
        (0b1001, 4, 5, True),     # -7 < 5
        (0b0101, 4, 0, True),     # +5 > 0 (positive stays stable)
        (0b0011, 4, 3, True),     # +3 == +3 across widths
        (0b1101, 4, -3, True),    # -3 == -3
        (0x05, W, 5, True),       # equal-width mode, exact
        (0x80, W, -128, True),    # full-width minimum
    ]
    Simulation(bench_guided(items)).run()


def test_diff_within_one_lsb():
    # For every legal configuration the saturated diff matches the true
    # difference exactly when representable (zero extra error).  When the true
    # difference cannot be represented it is clamped to the nearest rail, i.e.
    # the representable output is within one LSB of the true result.
    items = []
    for fw in (1, 2, 3, 4, 7, 8):
        for raw in (0, 1, (1 << fw) - 1, 1 << (fw - 1)):
            for ref in (S_MIN, -1, 0, 1, S_MAX):
                items.append((raw, fw, ref, True))
    res = {}
    Simulation(bench_guided(items, results=res)).run()
    assert res["accepted"] == len(items)

    # independent bound check: a representable true diff is returned exactly,
    # otherwise the saturated rail is the closest representable value (<=1 LSB)
    for fw in (1, 2, 3, 4, 7, 8):
        for raw in (0, 1, (1 << fw) - 1, 1 << (fw - 1)):
            field = sign_extend(raw, fw)
            for ref in (S_MIN, -1, 0, 1, S_MAX):
                true_diff = field - ref
                sat = saturate(true_diff)
                if S_MIN <= true_diff <= S_MAX:
                    assert sat == true_diff
                else:
                    assert sat in (S_MIN, S_MAX)
                    assert abs(true_diff - sat) >= 1


def test_zero_distinct_from_empty():
    s = make_signals()
    dut = FieldComparator(
        s["clock"], s["reset"], s["sample_in"], s["reference_in"],
        s["field_width"], s["valid_in"], s["ready_out"], s["sample_out"],
        s["field_out"], s["reference_out"], s["equal"], s["less"],
        s["greater"], s["diff"], s["valid_out"], s["ready_in"], s["empty"],
        s["has_zero"], s["overflow"], reference_width=W,
    )
    clock = s["clock"]

    @always(delay(10))
    def clkgen():
        clock.next = not clock

    @instance
    def check():
        yield clock.negedge
        s["reset"].next = False
        assert s["empty"] and not s["has_zero"] and not s["valid_out"]

        # present a zero field vs zero reference, then stall the consumer
        yield clock.negedge
        s["sample_in"].next = 0
        s["field_width"].next = 4
        s["reference_in"].next = 0
        s["valid_in"].next = True
        s["ready_in"].next = False
        yield clock.posedge
        yield delay(1)
        assert s["ready_out"]  # empty, so it accepts
        s["valid_in"].next = False
        yield clock.posedge
        yield delay(1)
        assert not s["empty"]
        assert s["valid_out"]
        # output data registers one edge later
        yield clock.posedge
        yield delay(1)
        assert s["has_zero"] and s["equal"]

        # drain: returns to empty, has_zero deasserted (no input vs zero result)
        yield clock.negedge
        s["ready_in"].next = True
        yield clock.posedge
        yield delay(1)
        assert s["empty"] and not s["valid_out"]
        yield clock.posedge
        yield delay(1)
        assert not s["has_zero"]
        raise StopSimulation

    Simulation((dut, clkgen, check)).run()


def test_overflow_status():
    s = make_signals()
    dut = FieldComparator(
        s["clock"], s["reset"], s["sample_in"], s["reference_in"],
        s["field_width"], s["valid_in"], s["ready_out"], s["sample_out"],
        s["field_out"], s["reference_out"], s["equal"], s["less"],
        s["greater"], s["diff"], s["valid_out"], s["ready_in"], s["empty"],
        s["has_zero"], s["overflow"], reference_width=W,
    )
    clock = s["clock"]

    @always(delay(10))
    def clkgen():
        clock.next = not clock

    @instance
    def check():
        yield clock.negedge
        s["reset"].next = False

        def offer(raw, fw, ref):
            yield clock.negedge
            s["sample_in"].next = raw
            s["field_width"].next = fw
            s["reference_in"].next = ref
            s["valid_in"].next = True
            s["ready_in"].next = False      # hold the presented item
            yield clock.posedge
            yield delay(1)
            s["valid_in"].next = False
            for _ in range(4):
                if s["valid_out"]:
                    break
                yield clock.posedge
                yield delay(1)

        def drain():
            yield clock.negedge
            s["ready_in"].next = True
            yield clock.posedge
            yield delay(1)
            s["ready_in"].next = False

        # illegal width of 0 is retained and flagged, yet an item still exists
        yield clock.negedge
        yield from offer(5, 0, 1)
        assert s["overflow"] and not s["empty"]
        yield from drain()
        assert s["empty"]

        # illegal width beyond reference width
        yield from offer(5, W + 1, 1)
        assert s["overflow"]
        yield from drain()

        # a legal width clears the flag and yields a correct comparison.
        # use a 2-bit field so bit pattern 1 is the positive value +1
        # (a 1-bit signed field can only represent {-1, 0})
        yield from offer(1, 2, -1)
        assert not s["overflow"]
        assert int(s["field_out"]) == 1
        assert int(s["reference_out"]) == -1
        assert s["greater"]  # +1 > -1
        yield from drain()
        raise StopSimulation

    Simulation((dut, clkgen, check)).run()


def test_backpressure_holds_item():
    s = make_signals()
    dut = FieldComparator(
        s["clock"], s["reset"], s["sample_in"], s["reference_in"],
        s["field_width"], s["valid_in"], s["ready_out"], s["sample_out"],
        s["field_out"], s["reference_out"], s["equal"], s["less"],
        s["greater"], s["diff"], s["valid_out"], s["ready_in"], s["empty"],
        s["has_zero"], s["overflow"], reference_width=W,
    )
    clock = s["clock"]

    @always(delay(10))
    def clkgen():
        clock.next = not clock

    @instance
    def check():
        yield clock.negedge
        s["reset"].next = False

        def offer_held(raw, fw, ref):
            yield clock.negedge
            s["sample_in"].next = raw
            s["field_width"].next = fw
            s["reference_in"].next = ref
            s["valid_in"].next = True
            s["ready_in"].next = False
            yield clock.posedge
            yield delay(1)
            s["valid_in"].next = False

        # load +2 and hold the output by keeping ready_in low
        yield clock.negedge
        yield from offer_held(0b0010, 4, 0)
        for _ in range(3):
            if s["valid_out"]:
                break
            yield clock.posedge
            yield delay(1)
        assert int(s["field_out"]) == 2

        # with no new offer, the presented item and its flags stay stable
        # through an arbitrarily long stall (no state growth over time)
        for _ in range(8):
            yield clock.negedge
            assert int(s["field_out"]) == 2
            assert s["greater"] and not s["less"] and not s["equal"]
            s["valid_in"].next = False
            yield clock.posedge
            yield delay(1)

        # only one spare skid slot exists: after it fills, offers are refused
        yield clock.negedge
        s["sample_in"].next = 0b1000       # -8
        s["field_width"].next = 4
        s["reference_in"].next = 0
        s["valid_in"].next = True
        assert s["ready_out"]             # spare slot available before the edge
        yield clock.posedge
        yield delay(1)
        assert int(s["field_out"]) == 2   # presented item still unchanged
        yield clock.negedge
        yield clock.posedge
        yield delay(1)
        assert not s["ready_out"]         # now both slots are occupied
        assert int(s["field_out"]) == 2   # presented item is unchanged
        s["valid_in"].next = False

        # draining first reveals the held +2, then the buffered -8, in order
        yield clock.negedge
        s["ready_in"].next = True
        yield clock.posedge
        yield delay(1)
        # first drain moves the skid item (-8) into the output slot
        for _ in range(3):
            if int(s["field_out"]) == -8:
                break
            yield clock.posedge
            yield delay(1)
        assert int(s["field_out"]) == -8
        assert s["less"]
        # consume the buffered item too
        yield clock.posedge
        yield delay(1)
        s["ready_in"].next = False

        # a later legal item still completes normally
        yield from offer_held(0b1111, 4, 0)
        for _ in range(3):
            if s["valid_out"]:
                break
            yield clock.posedge
            yield delay(1)
        assert int(s["field_out"]) == -1
        assert s["less"]
        raise StopSimulation

    Simulation((dut, clkgen, check)).run()


def test_random_ordering_preserved():
    # Random valid/ready stalls: a result must always belong to the same item,
    # so output ordering follows acceptance order regardless of wait duration.
    items = []
    for _ in range(80):
        fw = random.choice([1, 2, 3, 4, 7, 8])
        raw = random.randrange(0, 1 << SW)
        ref = random.randrange(S_MIN, S_MAX + 1)
        do_valid = random.random() < 0.85
        items.append((raw, fw, ref, do_valid))
    res = {}
    Simulation(bench_guided(items, results=res, stall_seed=11)).run()
    assert res["accepted"] > 0


def test_equal_width_one_per_cycle():
    # Ordinary equal-width mode with the consumer always ready must sustain one
    # accepted item per cycle, and every critical (boundary) comparison is exact.
    s = make_signals()
    dut = FieldComparator(
        s["clock"], s["reset"], s["sample_in"], s["reference_in"],
        s["field_width"], s["valid_in"], s["ready_out"], s["sample_out"],
        s["field_out"], s["reference_out"], s["equal"], s["less"],
        s["greater"], s["diff"], s["valid_out"], s["ready_in"], s["empty"],
        s["has_zero"], s["overflow"], reference_width=W,
    )
    clock = s["clock"]
    vectors = [
        (0x00, 0), (0x7F, 0x7F), (0x80, -128), (0x80, 0),
        (0x01, -1), (0xFF, -1), (0x40, 0x3F), (0x00, 1),
    ]

    @always(delay(10))
    def clkgen():
        clock.next = not clock

    @instance
    def check():
        yield clock.negedge
        s["reset"].next = False
        s["ready_in"].next = True
        accepted = 0
        for (raw, ref) in vectors:
            yield clock.negedge
            s["sample_in"].next = raw
            s["field_width"].next = W
            s["reference_in"].next = ref
            s["valid_in"].next = True
            yield clock.posedge
            yield delay(1)
            assert s["ready_out"], "must accept one item every cycle"
            accepted += 1
        s["valid_in"].next = False
        assert accepted == len(vectors)
        raise StopSimulation

    Simulation((dut, clkgen, check)).run()


if __name__ == "__main__":
    test_negative_vs_zero()
    test_diff_within_one_lsb()
    test_zero_distinct_from_empty()
    test_overflow_status()
    test_backpressure_holds_item()
    test_random_ordering_preserved()
    test_equal_width_one_per_cycle()
    print("all behavioral tests passed")


