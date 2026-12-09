"""Tests for negative sampling differences under both Lean division conventions."""

import time

import pytest

from leanclient.sampling import (
    MAX_EVIDENCE_BYTES,
    Case,
    Convention,
    GridEvaluator,
    Status,
    convert,
    convert_both,
    evaluate,
    evaluate_many,
    facts,
    readback,
    same_measurement,
)


@pytest.mark.unit
def test_negative_sample_difference_uses_each_convention():
    euclidean = convert(-7, 3, Convention.EUCLIDEAN)
    truncated = convert(-7, 3, "truncated")

    assert (euclidean.whole, euclidean.remainder) == (-3, 2)
    assert (truncated.whole, truncated.remainder) == (-2, -1)
    assert euclidean.convention is Convention.EUCLIDEAN
    assert truncated.convention is Convention.TRUNCATED


@pytest.mark.unit
def test_positive_inputs_agree_but_still_keep_their_convention():
    euclidean = convert(7, 3, "euclidean")
    truncated = convert(7, 3, "tdiv")

    assert euclidean.as_tuple() == truncated.as_tuple() == (2, 1)
    assert euclidean.convention is Convention.EUCLIDEAN
    assert truncated.convention is Convention.TRUNCATED
    assert euclidean != truncated
    assert same_measurement(euclidean, truncated)


@pytest.mark.unit
def test_both_conventions_reconstruct_the_same_measurement():
    for value, width in [
        (-7, 3),
        (-6, 3),
        (-1, 3),
        (0, 3),
        (7, 3),
        (-7, -3),
        (7, -3),
    ]:
        euclidean, truncated = convert_both(value, width)
        assert euclidean.valid and truncated.valid
        assert euclidean.measurement == value
        assert truncated.measurement == value
        assert same_measurement(euclidean, truncated)
        assert euclidean.facts.holds
        assert truncated.facts.holds


@pytest.mark.unit
def test_negative_exact_nonzero_and_zero_width_are_distinct():
    exact = convert(-6, 3, "euclidean")
    nonzero = convert(-7, 3, "euclidean")
    invalid_width = convert(-7, 0, "euclidean")

    assert exact.status is Status.OK and exact.case is Case.EXACT
    assert nonzero.status is Status.OK
    assert nonzero.case is Case.NONZERO_REMAINDER
    assert invalid_width.status is Status.ZERO_WIDTH
    assert invalid_width.case is Case.ZERO_WIDTH
    assert invalid_width.whole is None
    assert invalid_width.measurement is None
    assert exact != nonzero
    assert nonzero != invalid_width


@pytest.mark.unit
def test_unknown_and_invalid_inputs_have_independent_statuses():
    unknown = convert(-7, 3, "not-a-convention")
    invalid = convert("seven", 3, "euclidean")

    assert unknown.status is Status.UNKNOWN
    assert unknown.case is Case.UNKNOWN
    assert invalid.status is Status.INVALID
    assert invalid.case is Case.INVALID
    assert unknown != invalid
    assert not unknown.facts.holds
    assert not invalid.facts.holds


@pytest.mark.unit
def test_facts_for_arbitrary_inputs_follow_each_convention():
    euclidean = facts(-7, 3, "ediv")
    truncated = facts(-7, 3, "tmod")

    assert euclidean.holds
    assert truncated.holds
    assert euclidean.identity and truncated.identity
    assert euclidean.remainder_in_range and truncated.remainder_in_range
    assert euclidean.convention is Convention.EUCLIDEAN
    assert truncated.convention is Convention.TRUNCATED

    # Negative divisors exercise the same obligations.
    assert facts(7, -3, "euclidean").holds
    assert facts(-7, -3, "truncated").holds


@pytest.mark.unit
def test_positive_width_readback_is_preserved():
    assert readback(2, 1, 3) == 7
    assert readback(-2, -1, 3) == -7
    assert readback(-3, 2, 3) == -7
    assert readback(0, 0, 3) == 0


@pytest.mark.unit
def test_each_evaluation_gets_fresh_provenance():
    evaluator = GridEvaluator("test")
    first = evaluator.evaluate(-7, 3, "euclidean")
    second = evaluator.evaluate(-7, 3, "truncated")

    assert first.convention is Convention.EUCLIDEAN
    assert second.convention is Convention.TRUNCATED
    assert first.generation != second.generation
    assert first.proof_state != second.proof_state
    assert first.attribution["source"] == "actual"


@pytest.mark.unit
def test_same_intermediate_pair_still_identifies_the_convention():
    euclidean = convert(-6, 3, "euclidean")
    truncated = convert(-6, 3, "truncated")

    assert euclidean.as_tuple() == truncated.as_tuple() == (-2, 0)
    assert euclidean.convention is Convention.EUCLIDEAN
    assert truncated.convention is Convention.TRUNCATED


@pytest.mark.unit
def test_batch_of_two_hundred_is_fast_and_compact():
    items = [(-7 + (index % 5), 3) for index in range(200)]
    start = time.perf_counter()
    results = evaluate_many(items, convention="truncated")
    elapsed = time.perf_counter() - start

    assert len(results) == 200
    assert all(result.valid for result in results)
    assert all(
        result.measurement == value for result, (value, _) in zip(results, items)
    )
    assert elapsed < 15.0
    assert results.evidence_bytes < MAX_EVIDENCE_BYTES
    assert results.within_evidence_limit


@pytest.mark.unit
def test_one_invalid_record_does_not_stop_neighbours():
    results = evaluate_many(
        [(-6, 3), (0, 0), (None, 3), (-7, 3, "unknown"), (7, 3)], width=3
    )

    assert len(results) == 5
    assert results[0].valid
    assert results[0].measurement == -6
    assert results[1].status is Status.ZERO_WIDTH
    assert results[2].status is Status.INVALID
    assert results[3].status is Status.UNKNOWN
    assert results[4].valid
    assert results[4].measurement == 7


@pytest.mark.unit
def test_bool_is_not_silently_accepted_as_an_integer():
    assert convert(True, 3).status is Status.INVALID
    assert convert(-7, True).status is Status.INVALID


@pytest.mark.unit
def test_module_level_evaluate_is_usable_without_state_reset():
    result = evaluate(-7, 3, mode="euclidean")
    assert (result.whole, result.remainder) == (-3, 2)
    assert result.holds
