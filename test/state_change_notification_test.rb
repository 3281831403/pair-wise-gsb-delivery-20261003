# frozen_string_literal: true

require "test_helper"

class TestStateChangeNotification < Minitest::Test
  include CircuitBreakerHelper
  include TimeHelper

  SUBSCRIBER = :state_change_notification_test

  def setup
    @strio = StringIO.new
    Semian.logger = Logger.new(@strio)
    destroy_all_semian_resources
    Semian.register(
      :notification_testing,
      bulkhead: false,
      exceptions: [SomeError],
      error_threshold: 1,
      error_timeout: 5,
      success_threshold: 1,
    )
    @resource = Semian[:notification_testing]
  end

  def teardown
    Semian.unsubscribe(SUBSCRIBER)
    Semian.unsubscribe(:"#{SUBSCRIBER}_secondary")
    destroy_all_semian_resources
  end

  def test_state_change_event_carries_the_committed_state_generation_and_previous_state
    events = []
    live_state_inside = nil
    live_generation_inside = nil
    Semian.subscribe(SUBSCRIBER) do |event, breaker, _scope, _adapter, payload|
      next unless event == :state_change

      events << payload
      live_state_inside = breaker.state.value
      live_generation_inside = breaker.generation
    end

    trigger_error!

    open_event = events.last
    assert_equal(:open, open_event[:state])
    assert_equal(:closed, open_event[:previous_state])
    assert_equal(1, open_event[:generation])
    # The observer reads the state that is already rejecting requests.
    assert_equal(:open, live_state_inside)
    assert_equal(open_event[:generation], live_generation_inside)
    assert_predicate(@resource, :open?)
  end

  def test_caller_keeps_the_original_io_error_when_the_breaker_opens
    Semian.subscribe(SUBSCRIBER) { |_event, _breaker, _s, _a, _payload| }

    error = assert_raises(SomeError) do
      @resource.acquire { raise SomeError, "original io failure" }
    end

    assert_equal("original io failure", error.message)
    assert_predicate(@resource, :open?)
  end

  def test_a_failing_subscriber_does_not_stop_the_others_or_change_the_breaker
    second_saw_open = false
    diagnostic = nil

    Semian.subscribe(SUBSCRIBER) do |event, _breaker, _s, _a, _payload|
      raise "observer boom" if event == :state_change
    end
    Semian.subscribe(:"#{SUBSCRIBER}_secondary") do |event, breaker, _s, _a, payload = {}|
      if event == :state_change && payload[:state] == :open
        second_saw_open = breaker.open?
      elsif event == :subscriber_error
        diagnostic = payload[:error]
      end
    end

    trigger_error!

    assert(second_saw_open, "the waiting subscriber still observes the open state")
    assert_instance_of(Semian::Instrumentable::SubscriberError, diagnostic)
    assert_equal("observer boom", diagnostic.cause.message)
    assert_predicate(@resource, :open?)
  end

  def test_subscriber_error_event_keeps_the_failed_transition_generation
    diagnostic_payloads = []
    Semian.subscribe(SUBSCRIBER) do |event, _breaker, _s, _a, _payload|
      raise "observer boom" if event == :state_change
    end
    Semian.subscribe(:"#{SUBSCRIBER}_secondary") do |event, _breaker, _s, _a, payload = {}|
      diagnostic_payloads << payload if event == :subscriber_error
    end

    trigger_error!

    assert_equal(1, diagnostic_payloads.last[:generation])
    assert_equal(:open, diagnostic_payloads.last[:state])
  end

  def test_reentrant_acquire_inside_a_subscriber_uses_the_committed_generation_and_emits_one_event
    open_events = 0
    reentrant_outcome = nil

    Semian.subscribe(SUBSCRIBER) do |event, breaker, _s, _a, payload = {}|
      next unless event == :state_change && payload[:state] == :open

      open_events += 1
      assert(breaker.state_change_in_progress?)
      begin
        breaker.acquire { :never_reached }
      rescue Semian::OpenCircuitError => raised
        reentrant_outcome = raised
      end
    end

    trigger_error!

    assert_instance_of(Semian::OpenCircuitError, reentrant_outcome)
    assert_equal(1, open_events, "the open transition emits a single state_change event")
    assert_predicate(@resource, :open?)
  end

  def test_reentrant_reset_inside_the_open_event_does_not_undo_the_committed_open
    Semian.subscribe(SUBSCRIBER) do |event, breaker, _s, _a, payload = {}|
      breaker.reset if event == :state_change && payload[:state] == :open
    end

    trigger_error!

    assert_predicate(@resource, :open?)
    assert_equal(1, @resource.generation)
  end

  def test_subscriber_registration_changes_apply_to_the_next_event_not_the_in_flight_one
    open_events = 0
    later_events = []
    replacement_name = :"#{SUBSCRIBER}_replacement"

    Semian.subscribe(SUBSCRIBER) do |event, breaker, _s, _a, payload = {}|
      next unless event == :state_change && breaker.name == :notification_testing

      if payload[:state] == :open
        open_events += 1
        Semian.subscribe(replacement_name) do |event2, breaker2, _s2, _a2, payload2 = {}|
          later_events << payload2[:state] if event2 == :state_change && breaker2.name == :notification_testing
        end
        Semian.unsubscribe(SUBSCRIBER)
      end
    end

    trigger_error!

    assert_equal(1, open_events, "the in-flight event keeps its subscriber snapshot")
    assert(Semian.subscribers.key?(replacement_name))
    refute(Semian.subscribers.key?(SUBSCRIBER))

    time_travel(@resource.circuit_breaker.error_timeout + 1) do
      @resource.acquire { nil }
    end

    assert_includes(later_events, :closed)
    assert_predicate(@resource, :closed?)
  ensure
    Semian.unsubscribe(replacement_name)
  end

  def test_a_logging_failure_does_not_block_or_undo_a_committed_transition
    bad_logger = Object.new
    def bad_logger.info(*)
      raise "logger boom"
    end

    def bad_logger.warn(*)
      raise "warn boom"
    end

    Semian.logger = bad_logger

    trigger_error!
    assert_predicate(@resource, :open?)
    assert_equal(1, @resource.generation)
  end
end
