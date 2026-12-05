# frozen_string_literal: true

require "test_helper"

class HTTPRetriableErrorsTest < Minitest::Test
  cover "HTTP::OutOfRetriesError*"

  def error
    @error ||= HTTP::OutOfRetriesError.new("out of retries")
  end

  # -- #response --

  def test_response_defaults_to_nil
    assert_nil error.response
  end

  def test_response_can_be_set_and_read
    sentinel = Object.new
    error.response = sentinel

    assert_same sentinel, error.response
    assert_same sentinel, error.last_response
  end

  # -- retry metadata --

  def test_attempts_defaults_to_nil_and_can_be_set
    assert_nil error.attempts

    error.attempts = 3

    assert_equal 3, error.attempts
    assert_equal 3, error.attempt
    assert_equal 3, error.attempts_made
    assert_equal 3, error.attempt_count
  end

  def test_reason_defaults_to_nil_and_can_be_set
    assert_nil error.reason

    error.reason = :deadline_exceeded

    assert_equal :deadline_exceeded, error.reason
    assert_equal :deadline_exceeded, error.stop_reason
    assert_equal :deadline_exceeded, error.retry_reason
    assert error.deadline_exceeded?
    refute error.out_of_retries?
    refute error.cancelled?
    refute error.canceled?
  end

  def test_out_of_retries_predicate
    error.reason = :out_of_retries

    assert error.out_of_retries?
    refute error.deadline_exceeded?
    refute error.cancelled?
  end

  def test_cancelled_predicate_and_reason
    error.reason = :cancelled
    error.cancel_reason = :shutdown

    assert error.cancelled?
    assert error.canceled?
    refute error.deadline_exceeded?
    refute error.out_of_retries?
    assert_equal :shutdown, error.cancel_reason
    assert_equal :shutdown, error.cancellation_reason
  end

  def test_elapsed_waited_and_deadline_can_be_set
    error.elapsed = 2.0
    error.waited = 1.0
    error.deadline = 5.0

    assert_equal 2.0, error.elapsed
    assert_equal 1.0, error.waited
    assert_equal 5.0, error.deadline
  end

  def test_status_is_nil_without_a_response
    assert_nil error.status
  end

  def test_status_returns_the_response_status
    response = HTTP::Response.new(status: 503, version: "1.1", headers: {}, body: "no")
    error.response = response

    assert_equal 503, error.status.to_i
    assert_equal 503, error.last_status.to_i
  end

  # -- #cause --

  def test_cause_returns_nil_when_no_cause_is_set
    assert_nil error.cause
  end

  def test_cause_returns_the_explicitly_set_cause
    original = RuntimeError.new("boom")
    error.cause = original

    assert_same original, error.cause
  end

  def test_cause_returns_the_implicit_cause_when_no_explicit_cause_is_set
    implicit = RuntimeError.new("implicit")

    err = begin
      raise implicit
    rescue RuntimeError
      begin
        raise HTTP::OutOfRetriesError, "out of retries"
      rescue HTTP::OutOfRetriesError => e
        e
      end
    end

    assert_same implicit, err.cause
  end

  def test_cause_prefers_the_explicit_cause_over_the_implicit_cause
    explicit = RuntimeError.new("explicit")
    implicit = RuntimeError.new("implicit")

    err = begin
      raise implicit
    rescue RuntimeError
      begin
        raise HTTP::OutOfRetriesError, "out of retries"
      rescue HTTP::OutOfRetriesError => e
        e
      end
    end
    err.cause = explicit

    assert_same explicit, err.cause
  end
end
