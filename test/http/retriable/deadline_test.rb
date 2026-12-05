# frozen_string_literal: true

require "test_helper"

class UserCancelled < StandardError
end

class DeadlineLogicalClock
  attr_reader :time, :sleeps

  def initialize(time = 0.0)
    @time = time
    @sleeps = []
  end

  def now
    @time
  end

  def sleep(seconds)
    @sleeps << seconds
    @time += seconds
  end

  def advance(seconds)
    @time += seconds
  end
end

class DeadlineFailingClock < DeadlineLogicalClock
  attr_reader :exception_class

  def initialize(exception_class)
    super()
    @exception_class = exception_class
  end

  def sleep(seconds)
    @sleeps << seconds
    raise exception_class, "cancelled"
  end
end

class DeadlineOversleepClock < DeadlineLogicalClock
  def sleep(seconds)
    @sleeps << seconds
    @time += seconds + 0.1
  end
end

class DeadlineCallClock
  attr_reader :time

  def initialize
    @time = 0.0
  end

  def call
    @time
  end

  def sleep(seconds)
    @time += seconds
  end
end

class DeadlineMonotonicClock
  def initialize
    @time = 0.0
  end

  def monotonic_time
    @time
  end

  def sleep(seconds)
    @time += seconds
  end
end

class DeadlineTimeClock
  attr_reader :time

  def initialize
    @time = 0.0
  end
end

class HTTPRetriableDeadlineTest < Minitest::Test
  cover "HTTP::Retriable::Performer*"

  def request
    @request ||= HTTP::Request.new(verb: :get, uri: "http://example.com")
  end

  def client
    @client ||= fake(close: nil)
  end

  def response(status: 503, retry_after: nil, body: "Service Unavailable")
    headers = retry_after ? { "Retry-After" => retry_after.to_s } : {}
    HTTP::Response.new(
      status: status,
      version: "1.1",
      headers: headers,
      body: body,
      request: request
    )
  end

  def performer(clock: DeadlineLogicalClock.new, **options)
    HTTP::Retriable::Performer.new(clock: clock, delay: 0, tries: 5, **options)
  end

  def perform(performer, &block)
    performer.perform(client, request, &block)
  end

  def assert_deadline_error(error, attempts:, status:, body:)
    assert_kind_of HTTP::OutOfRetriesError, error
    assert_equal :deadline_exceeded, error.reason
    assert_equal attempts, error.attempts
    assert_equal status, error.response.status.to_i
    assert_equal body, error.response.to_s
  end

  # -- deadline behavior --

  def test_deadline_does_not_wait_or_retry_when_retry_after_exceeds_remaining_time
    clock = DeadlineLogicalClock.new
    writes = []
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline: 5, retry_statuses: [503])) do
        writes << clock.now
        clock.advance(2)
        response(retry_after: 6)
      end
    end

    assert_deadline_error(err, attempts: 1, status: 503, body: "Service Unavailable")
    assert_equal [0.0], writes
    assert_empty clock.sleeps
    assert_equal 0.0, err.waited
    assert_equal 2.0, err.elapsed
    assert_includes err.message, "deadline exceeded"
  end

  def test_deadline_retries_when_delay_exactly_fits_remaining_time
    clock = DeadlineLogicalClock.new
    writes = []
    result = perform(performer(clock: clock, deadline: 5, delay: 3, retry_statuses: [503])) do
      writes << clock.now
      if writes.one?
        clock.advance(2)
        response
      else
        response(status: 200, body: "ok")
      end
    end

    assert_equal 200, result.status.to_i
    assert_equal [0.0, 5.0], writes
    assert_equal [3.0], clock.sleeps
  end

  def test_deadline_counts_time_spent_by_each_attempt
    clock = DeadlineLogicalClock.new
    writes = []
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline: 10, retry_statuses: [503])) do
        writes << clock.now
        clock.advance(4)
        response(retry_after: 5)
      end
    end

    assert_deadline_error(err, attempts: 2, status: 503, body: "Service Unavailable")
    assert_equal [0.0, 9.0], writes
    assert_equal [5.0], clock.sleeps
    assert_equal 13.0, err.elapsed
    assert_equal 5.0, err.waited
    assert_includes err.message, "2 attempts"
  end

  def test_deadline_can_expire_before_the_first_attempt
    clock = DeadlineLogicalClock.new(1.0)
    writes = []
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline_at: 0.0, retry_statuses: [503])) do
        writes << clock.now
        response
      end
    end

    assert_equal :deadline_exceeded, err.reason
    assert_equal 0, err.attempts
    assert_nil err.response
    assert_empty writes
  end

  def test_deadline_after_a_wait_preserves_the_last_response
    clock = DeadlineOversleepClock.new
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline: 5, retry_statuses: [503])) do
        clock.advance(2) if clock.time.zero?
        response(status: clock.time < 5 ? 503 : 200, retry_after: 3)
      end
    end

    assert_deadline_error(err, attempts: 1, status: 503, body: "Service Unavailable")
    assert_equal [3.0], clock.sleeps
  end

  def test_deadline_accepts_a_time_value
    clock = DeadlineLogicalClock.new
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline: Time.now - 10, retry_statuses: [503]))
    end

    assert_equal :deadline_exceeded, err.reason
    assert_equal 0, err.attempts
  end

  def test_expires_at_accepts_an_absolute_time_value
    clock = DeadlineLogicalClock.new
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, expires_at: Time.now - 10, retry_statuses: [503]))
    end

    assert_equal :deadline_exceeded, err.reason
    assert_equal 0, err.attempts
  end

  def test_deadline_accepts_a_callable
    clock = DeadlineLogicalClock.new
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline: -> { 1 }, retry_statuses: [503])) do
        clock.advance(2)
        response
      end
    end

    assert_equal :deadline_exceeded, err.reason
    assert_equal 1, err.attempts
  end

  def test_deadline_accepts_an_absolute_numeric_value
    clock = DeadlineLogicalClock.new(1.0)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline_at: 0.0, retry_statuses: [503]))
    end

    assert_equal :deadline_exceeded, err.reason
    assert_equal 0, err.attempts
  end

  def test_deadline_at_accepts_a_callable
    clock = DeadlineLogicalClock.new(1.0)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, deadline_at: -> { 0.0 }, retry_statuses: [503]))
    end

    assert_equal :deadline_exceeded, err.reason
    assert_equal 0, err.attempts
  end

  def test_deadline_aliases_are_supported
    clock = DeadlineLogicalClock.new
    result = perform(performer(clock: clock, max_time: 10, retry_statuses: [503])) do
      response(status: 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
  end

  def test_max_attempts_mode_still_raises_with_last_response
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(tries: 2, delay: 0, retry_statuses: [503])) { response }
    end

    assert_equal :out_of_retries, err.reason
    assert_equal 2, err.attempts
    assert_equal 503, err.response.status.to_i
    assert_equal "Service Unavailable", err.response.to_s
  end

  def test_chainable_retriable_accepts_deadline_and_cancellation_options
    session = HTTP.retriable(deadline: 5, cancel_reason: :shutdown)

    assert_kind_of HTTP::Session, session
    assert_equal 5, session.default_options.retriable[:deadline]
    assert_equal :shutdown, session.default_options.retriable[:cancel_reason]
  end

  # -- clock shapes --

  def test_clock_can_be_callable
    clock = DeadlineCallClock.new
    result = perform(performer(clock: clock, deadline: 10, retry_statuses: [503])) do
      response(status: 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
  end

  def test_clock_can_expose_monotonic_time
    clock = DeadlineMonotonicClock.new
    result = perform(performer(clock: clock, deadline: 10, retry_statuses: [503])) do
      response(status: 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
  end

  def test_clock_can_expose_time
    clock = DeadlineTimeClock.new
    result = perform(performer(clock: clock, deadline: 10, retry_statuses: [503])) do
      response(status: 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
  end

  def test_clock_can_be_a_numeric_value
    result = perform(performer(clock: 0.0, deadline_at: 0.0, retry_statuses: [503])) do
      response(status: 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
  end

  # -- cancellation --

  def test_cancellation_before_wait_stops_with_reason
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: -> { true }, cancel_reason: :shutdown, retry_statuses: [503])) do
        response
      end
    end

    assert_equal :cancelled, err.reason
    assert_equal :shutdown, err.cancel_reason
    assert_equal 1, err.attempts
    assert_equal "Service Unavailable", err.response.to_s
  end

  def test_cancellation_can_supply_its_own_reason
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: -> { :budget_owner_gone }, retry_statuses: [503])) do
        response
      end
    end

    assert_equal :cancelled, err.reason
    assert_equal :budget_owner_gone, err.cancel_reason
  end

  def test_cancellation_predicate_can_raise_a_cancellation_exception
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: -> { raise UserCancelled, "stop" }, retry_statuses: [503])) do
        response
      end
    end

    assert_equal :cancelled, err.reason
    assert_kind_of UserCancelled, err.cause
  end

  def test_unrelated_exception_from_cancellation_predicate_propagates
    assert_raises(RuntimeError) do
      perform(performer(cancel: -> { raise RuntimeError, "boom" }, retry_statuses: [503])) do
        response
      end
    end
  end

  def test_cancellation_token_with_cancelled_predicate
    token = fake(cancelled?: true)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: token, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
  end

  def test_cancellation_token_with_canceled_predicate
    token = fake(canceled?: true)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: token, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
  end

  def test_cancellation_token_with_aborted_predicate
    token = fake(aborted?: true)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: token, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
  end

  def test_cancellation_exception_class_stops_the_wait
    clock = DeadlineFailingClock.new(UserCancelled)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, delay: 1, cancel: UserCancelled,
                       retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
    assert_kind_of UserCancelled, err.cause
    assert_equal 1, err.attempts
    assert_equal [1.0], clock.sleeps
  end

  def test_cancellation_exception_is_recognized_by_class_name
    clock = DeadlineFailingClock.new(UserCancelled)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, delay: 1, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
  end

  def test_interrupt_during_wait_is_treated_as_cancellation
    clock = DeadlineFailingClock.new(Interrupt)
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, delay: 1, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
  end

  def test_unrelated_exception_during_wait_propagates
    clock = DeadlineFailingClock.new(RuntimeError)

    assert_raises(RuntimeError) do
      perform(performer(clock: clock, delay: 1, retry_statuses: [503])) { response }
    end
  end

  def test_cancellation_exception_from_on_retry_is_wrapped
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(delay: 1, retry_statuses: [503],
                       on_retry: ->(*) { raise UserCancelled, "stop" })) { response }
    end

    assert_equal :cancelled, err.reason
    assert_kind_of UserCancelled, err.cause
  end

  def test_unrelated_exception_from_on_retry_propagates
    assert_raises(RuntimeError) do
      perform(performer(delay: 1, retry_statuses: [503],
                       on_retry: ->(*) { raise RuntimeError, "boom" })) { response }
    end
  end

  def test_on_retry_hash_can_request_cancellation
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(delay: 0, retry_statuses: [503],
                       on_retry: ->(*) { { cancel: :caller_stopped } })) { response }
    end

    assert_equal :cancelled, err.reason
    assert_equal :caller_stopped, err.cancel_reason
  end

  def test_on_retry_hash_without_cancel_key_does_not_cancel
    calls = 0
    result = perform(performer(delay: 0, retry_statuses: [503],
                              on_retry: ->(*) { calls += 1; {} })) do
      response(status: calls.zero? ? 503 : 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
    assert_equal 1, calls
  end

  def test_on_retry_symbol_can_request_cancellation
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(delay: 0, retry_statuses: [503],
                       on_retry: ->(*) { :cancel })) { response }
    end

    assert_equal :cancelled, err.reason
    assert_equal :cancel, err.cancel_reason
  end

  def test_on_retry_false_can_request_cancellation
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(delay: 0, retry_statuses: [503],
                       on_retry: ->(*) { false })) { response }
    end

    assert_equal :cancelled, err.reason
    assert_equal :cancelled, err.cancel_reason
  end

  def test_cancellation_is_checked_again_after_waiting
    started = []
    clock = DeadlineLogicalClock.new
    cancel = lambda do
      if started.empty?
        started << true
        nil
      else
        :cancelled_while_waiting
      end
    end

    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(clock: clock, delay: 1, cancel: cancel, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
    assert_equal :cancelled_while_waiting, err.cancel_reason
    assert_equal [1.0], clock.sleeps
    assert_equal 1, err.attempts
  end

  def test_cancellation_without_a_response_preserves_the_exception
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: -> { true }, exceptions: [HTTP::TimeoutError])) do
        raise HTTP::TimeoutError, "timed out"
      end
    end

    assert_equal :cancelled, err.reason
    assert_nil err.response
    assert_kind_of HTTP::TimeoutError, err.cause
  end

  def test_boolean_cancellation_token_cancels_immediately
    err = assert_raises(HTTP::OutOfRetriesError) do
      perform(performer(cancel: true, retry_statuses: [503])) { response }
    end

    assert_equal :cancelled, err.reason
  end

  def test_zero_delay_with_non_cancelling_predicate_retries
    calls = 0
    result = perform(performer(cancel: -> { false }, delay: 0, retry_statuses: [503])) do
      calls += 1
      response(status: calls == 1 ? 503 : 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
  end

  def test_cancellation_without_a_sleep_override_is_checked_between_slices
    calls = 0
    sleeps = []
    local = performer(clock: nil, cancel: lambda { (calls += 1) > 2 },
                      delay: 0.01, retry_statuses: [503])
    local.define_singleton_method(:sleep) { |seconds| sleeps << seconds }

    err = assert_raises(HTTP::OutOfRetriesError) do
      local.perform(client, request) { response }
    end

    assert_equal :cancelled, err.reason
    assert_equal [0.01], sleeps
  end

  def test_non_cancelling_predicate_waits_in_slices
    sleeps = []
    calls = 0
    local = performer(clock: nil, cancel: -> { false }, delay: 0.1, retry_statuses: [503])
    local.define_singleton_method(:sleep) { |seconds| sleeps << seconds }

    result = local.perform(client, request) do
      calls += 1
      response(status: calls == 1 ? 503 : 200, body: "ok")
    end

    assert_equal 200, result.status.to_i
    assert_equal [0.05, 0.05], sleeps
  end
end
