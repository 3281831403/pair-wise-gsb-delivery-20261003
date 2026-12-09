"""Pure-python reference for fixed-point requantization with status flags."""

ROUND_EVEN = "even"
ROUND_ZERO = "zero"


def requantize(raw, in_width, in_point, out_width, out_point,
               signed=True, mode=ROUND_EVEN):
    """Return (value, exact, rounded, saturated) after requantization.

    raw: integer code in the source fixed-point format.
    Categories are mutually exclusive on the *pre-saturation* conversion:
      exact     - no information lost and no clipping
      rounded   - discarded bits carried information (precision loss),
                  result still inside the destination range
      saturated - the rounded magnitude exceeds the destination range
    """
    diff = in_point - out_point

    if diff <= 0:
        shifted = raw << (-diff)
        rounded = shifted
        precision_lost = False
    else:
        if signed:
            neg = raw < 0
            mag = -raw if neg else raw
            mainpart = mag >> diff
            fragment = mag & ((1 << diff) - 1)
            half = 1 << (diff - 1)
            precision_lost = fragment != 0
            if mode == ROUND_EVEN:
                if fragment > half or (fragment == half and (mainpart & 1)):
                    mainpart += 1
            rounded = -mainpart if neg else mainpart
        else:
            mainpart = raw >> diff
            fragment = raw & ((1 << diff) - 1)
            half = 1 << (diff - 1)
            precision_lost = fragment != 0
            if mode == ROUND_EVEN:
                if fragment > half or (fragment == half and (mainpart & 1)):
                    mainpart += 1
            rounded = mainpart

    if signed:
        lo = -(1 << (out_width - 1))
        hi = (1 << (out_width - 1)) - 1
    else:
        lo = 0
        hi = (1 << out_width) - 1

    saturated = rounded < lo or rounded > hi
    value = max(lo, min(hi, rounded))
    exact = (not precision_lost) and (not saturated)
    rounded_flag = precision_lost and (not saturated)
    return value, exact, rounded_flag, saturated


if __name__ == "__main__":
    rows = [12, 20, -12, -20, -63, 60, 61, 83, -84, -2, -4, 4, 56]
    out = [requantize(v, 10, 3, 4, 0) for v in rows]
    print("values:", [r[0] for r in out])
    print("expect:", [2, 2, -2, -2, -8, 7, 7, 7, -8, 0, 0, 0, 7])
    for v, r in zip(rows, out):
        print(v, r)
