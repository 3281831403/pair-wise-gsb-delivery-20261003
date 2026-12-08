from narrow_normalizer.testing import expected_sequence, stream_tb


def test_second_result_held_for_two_cycles_keeps_bundle():
    width, out_width = 7, 3
    values = [0b1010101, 0b0001000, 0b1100011, 0, 1]
    collected = []

    # The second output (index 1) is held for two full read-side stalls.
    ready_schedule = {1: 2}
    stream_tb(
        width, out_width, values, ready_schedule, collected
    ).run_sim()

    assert collected == expected_sequence(values, width, out_width)

    # The held transaction is the second input: its data, shift and sticky
    # fields must remain mutually consistent after the stall.
    held = collected[1]
    held_data, held_shift, held_sticky, held_zero = held
    assert held_zero == 0
    assert held_shift == 3
    assert held_data == 4


def test_repeated_stalls_never_corrupt_bundles():
    width, out_width = 8, 4
    values = [0, 1, 0xFF, 0b10000001, 0b00001111, 0b10101010]
    collected = []
    schedule = {index: 2 for index in range(len(values))}
    stream_tb(width, out_width, values, schedule, collected).run_sim()
    assert collected == expected_sequence(values, width, out_width)
