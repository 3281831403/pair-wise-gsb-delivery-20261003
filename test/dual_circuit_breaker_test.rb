# frozen_string_literal: true

require "test_helper"

class TestDualCircuitBreaker < Minitest::Test
  def setup
    Semian.reset!
    @use_adaptive_flag = true
    Semian::DualCircuitBreaker.adaptive_circuit_breaker_selector(->(_resource) {
      @use_adaptive_flag
    })
  end

  def teardown
    Semian.destroy_all_resources
  end

  def test_creates_both_circuit_breakers
    resource = create_dual_resource

    assert_instance_of(Semian::DualCircuitBreaker, resource.circuit_breaker)
    assert_instance_of(Semian::DualCircuitBreaker::ChildClassicCircuitBreaker, resource.circuit_breaker.classic_circuit_breaker)
    assert_instance_of(Semian::DualCircuitBreaker::ChildAdaptiveCircuitBreaker, resource.circuit_breaker.adaptive_circuit_breaker)
  end

  def test_uses_classic_when_use_adaptive_returns_false
    resource = create_dual_resource
    @use_adaptive_flag = false

    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildClassicCircuitBreaker, resource.circuit_breaker.active_circuit_breaker)
  end

  def test_uses_adaptive_when_use_adaptive_returns_true
    resource = create_dual_resource
    @use_adaptive_flag = true

    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildAdaptiveCircuitBreaker, resource.circuit_breaker.active_circuit_breaker)
  end

  def test_can_switch_between_breakers_at_runtime
    resource = create_dual_resource

    # Start with classic
    @use_adaptive_flag = false
    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildClassicCircuitBreaker, resource.circuit_breaker.active_circuit_breaker)

    # Switch to adaptive
    @use_adaptive_flag = true
    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildAdaptiveCircuitBreaker, resource.circuit_breaker.active_circuit_breaker)

    # Switch back to classic
    @use_adaptive_flag = false
    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildClassicCircuitBreaker, resource.circuit_breaker.active_circuit_breaker)
  end

  def test_block_outcomes_are_attributed_to_the_admitting_breaker_only
    resource = create_dual_resource
    @use_adaptive_flag = false

    classic_cb = resource.circuit_breaker.classic_circuit_breaker
    adaptive_cb = resource.circuit_breaker.adaptive_circuit_breaker

    # A request admitted by the classic breaker records its success/failure on that decision only.
    # The sibling adaptive breaker must not treat that same request as its own result.
    resource.acquire { "success" }

    assert_equal(0, adaptive_cb.pid_controller.metrics[:current_window_requests][:success])

    begin
      resource.acquire { raise TestError, "test error" }
    rescue TestError
      nil
    end

    assert_equal(1, classic_cb.instance_variable_get(:@errors).size)
    assert_nil(adaptive_cb.last_error)
    assert_equal(0, adaptive_cb.pid_controller.metrics[:current_window_requests][:error])
  end

  def test_credential_free_marks_still_mirror_both_breakers
    resource = create_dual_resource
    @use_adaptive_flag = false

    classic_cb = resource.circuit_breaker.classic_circuit_breaker
    adaptive_cb = resource.circuit_breaker.adaptive_circuit_breaker

    resource.mark_failed(TestError.new("legacy error"))

    assert_equal(1, classic_cb.instance_variable_get(:@errors).size)
    assert_equal("legacy error", adaptive_cb.last_error.message)
    assert_equal(1, adaptive_cb.pid_controller.metrics[:current_window_requests][:error])
  end

  def test_destroy_destroys_both_breakers
    resource = create_dual_resource

    resource.circuit_breaker.destroy

    assert(resource.circuit_breaker.adaptive_circuit_breaker.instance_variable_get(:@stopped))
  end

  def test_handles_use_adaptive_check_errors_gracefully
    resource = Semian.register(
      :test_error_handling,
      dual_circuit_breaker: true,
      success_threshold: 2,
      error_threshold: 3,
      error_timeout: 5,
      tickets: 5,
      timeout: 0.5,
      exceptions: [TestError],
    )

    Semian::DualCircuitBreaker.adaptive_circuit_breaker_selector(->(_resource) { raise StandardError, "check failed" })

    success_count = 0
    resource.acquire { success_count += 1 }

    assert_equal(1, success_count)
    assert_instance_of(Semian::DualCircuitBreaker::ChildClassicCircuitBreaker, resource.circuit_breaker.active_circuit_breaker)
  end

  def test_with_bulkhead_enabled
    resource = Semian.register(
      :test_with_bulkhead,
      dual_circuit_breaker: true,
      success_threshold: 2,
      error_threshold: 3,
      error_timeout: 5,
      tickets: 2,
      timeout: 0.5,
      exceptions: [TestError],
    )

    assert(resource.bulkhead)
    assert_equal(2, resource.tickets)
  end

  def test_env_variable_disables_dual_breaker
    ENV["SEMIAN_CIRCUIT_BREAKER_DISABLED"] = "1"

    resource = Semian.register(
      :test_disabled,
      dual_circuit_breaker: true,
      success_threshold: 2,
      error_threshold: 3,
      error_timeout: 5,
      tickets: 2,
    )

    assert_nil(resource.circuit_breaker)
  ensure
    ENV.delete("SEMIAN_CIRCUIT_BREAKER_DISABLED")
  end

  def test_both_breakers_track_last_error
    resource = create_dual_resource
    @use_adaptive_flag = false

    begin
      resource.acquire { raise TestError, "test error" }
    rescue TestError
      nil # expected
    end

    assert_equal("test error", resource.circuit_breaker.last_error.message)
    assert_equal("test error", resource.circuit_breaker.classic_circuit_breaker.last_error.message)
    assert_nil(resource.circuit_breaker.adaptive_circuit_breaker.last_error)
  end

  def test_active_breaker_type
    resource = create_dual_resource

    @use_adaptive_flag = false
    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildClassicCircuitBreaker, resource.circuit_breaker.classic_circuit_breaker)

    @use_adaptive_flag = true
    resource.acquire { "success" }

    assert_instance_of(Semian::DualCircuitBreaker::ChildAdaptiveCircuitBreaker, resource.circuit_breaker.adaptive_circuit_breaker)
  end

  def test_notifies_on_mode_change
    resource = create_dual_resource
    notifications = []

    subscription = Semian.subscribe do |event, _, _, _, payload|
      notifications << { event: event, payload: payload } if event == :circuit_breaker_mode_change
    end

    @use_adaptive_flag = false
    resource.acquire { "success" }

    @use_adaptive_flag = true
    resource.acquire { "success" }

    assert_equal(1, notifications.size)
    assert_equal(:classic, notifications[0][:payload][:old_mode])
    assert_equal(:adaptive, notifications[0][:payload][:new_mode])

    @use_adaptive_flag = false
    resource.acquire { "success" }

    assert_equal(2, notifications.size)
    assert_equal(:adaptive, notifications[1][:payload][:old_mode])
    assert_equal(:classic, notifications[1][:payload][:new_mode])
  ensure
    Semian.unsubscribe(subscription)
  end

  def test_dual_circuit_breaker_is_not_used_when_configuration_is_not_specified
    resource = Semian.register(
      :test_classic_circuit_breaker,
      circuit_breaker: true,
      success_threshold: 2,
      error_threshold: 3,
      error_timeout: 5,
      tickets: 5,
      timeout: 0.5,
      exceptions: [TestError],
    )

    assert_instance_of(Semian::CircuitBreaker, resource.circuit_breaker)
    refute_instance_of(Semian::DualCircuitBreaker, resource.circuit_breaker)
    refute_instance_of(Semian::AdaptiveCircuitBreaker, resource.circuit_breaker)
  end

  def test_acquire_yields_an_admission_credential_pinning_the_decision
    resource = create_dual_resource
    @use_adaptive_flag = false

    admission = nil
    resource.acquire(scope: :connection, adapter: :mysql) { |_protected, token| admission = token }

    assert_instance_of(Semian::Admission, admission)
    assert_equal(:classic, admission.breaker_type)
    assert_equal(:connection, admission.scope)
    assert_equal(:mysql, admission.adapter)
    assert(admission.settled?)
    assert_equal(:success, admission.state)
  end

  def test_blocks_without_credential_keep_working
    resource = create_dual_resource

    assert_equal("ok", resource.acquire { "ok" })

    captured_resource = nil
    resource.acquire { |protected_resource| captured_resource = protected_resource }
    assert_same(resource, captured_resource)
  end

  def test_admission_ids_are_unique_and_monotonic
    resource = create_dual_resource

    ids = []
    3.times { resource.acquire { |_protected, token| ids << token.id } }

    assert_equal(ids, ids.uniq)
    assert_equal(ids.sort, ids)
  end

  def test_late_failure_is_reported_on_the_admitting_breaker_after_a_mode_switch
    resource = create_dual_resource
    dual = resource.circuit_breaker
    classic_cb = dual.classic_circuit_breaker
    adaptive_cb = dual.adaptive_circuit_breaker

    # A goes through classic and returns an object whose I/O is still in flight.
    @use_adaptive_flag = false
    admission_a = nil
    resource.acquire(scope: :connection, adapter: :mysql) do |_protected, token|
      admission_a = token.defer!
      :inflight
    end

    assert_equal(:classic, admission_a.breaker_type)
    assert(admission_a.deferred?)
    refute(admission_a.settled?)
    assert_equal(0, classic_cb.instance_variable_get(:@errors).size)

    # B goes through adaptive and completes before A's failure is reported.
    @use_adaptive_flag = true
    resource.acquire { "completed" }
    assert_equal(:adaptive, dual.active_breaker_type)

    # A's adapter reports the connection failure from a later callback.
    admission_a.report_failed(TestError.new("late connection failure"))

    assert(admission_a.settled?)
    assert_equal(:failure, admission_a.state)
    assert_equal(1, classic_cb.instance_variable_get(:@errors).size)
    assert_equal("late connection failure", classic_cb.last_error.message)
    # The bypassed adaptive statistics show no error for this call.
    assert_nil(adaptive_cb.last_error)
    assert_equal(0, adaptive_cb.pid_controller.metrics[:current_window_requests][:error])
  end

  def test_repeated_delivery_of_the_same_credential_settles_only_once
    resource = create_dual_resource
    @use_adaptive_flag = false
    classic_cb = resource.circuit_breaker.classic_circuit_breaker

    admission = nil
    resource.acquire { |_protected, token| admission = token.defer! }

    error = TestError.new("first")
    admission.report_failed(error)
    admission.report_failed(TestError.new("second"))
    admission.report_failed(error)

    assert_equal(:failure, admission.state)
    assert_equal(1, classic_cb.instance_variable_get(:@errors).size)
  end

  def test_deferred_admission_can_report_success_later
    resource = create_dual_resource
    @use_adaptive_flag = true
    adaptive_cb = resource.circuit_breaker.adaptive_circuit_breaker

    admission = nil
    resource.acquire(scope: :query, adapter: :http) { |_protected, token| admission = token.defer! }

    before = adaptive_cb.pid_controller.metrics[:current_window_requests][:success]
    admission.report_succeeded
    after = adaptive_cb.pid_controller.metrics[:current_window_requests][:success]

    assert_equal(before + 1, after)
    assert_equal(:success, admission.state)

    # A duplicate success report must not be counted again.
    admission.report_succeeded
    assert_equal(after, adaptive_cb.pid_controller.metrics[:current_window_requests][:success])
  end

  def test_defer_keeps_admission_open_until_an_outcome_is_reported
    resource = create_dual_resource

    admission = nil
    resource.acquire { |_protected, token| admission = token.defer! }

    refute(admission.settled?)
    admission.report_succeeded
    assert(admission.settled?)
  end

  def test_failure_raised_inside_block_still_settles_a_deferred_admission
    resource = create_dual_resource
    @use_adaptive_flag = false
    classic_cb = resource.circuit_breaker.classic_circuit_breaker

    admission = nil
    assert_raises(TestError) do
      resource.acquire do |_protected, token|
        admission = token.defer!
        raise TestError, "raised in block"
      end
    end

    assert_equal(:failure, admission.state)
    assert_equal(1, classic_cb.instance_variable_get(:@errors).size)
  end

  def test_settlement_notification_carries_correlation_and_scope_adapter
    resource = create_dual_resource
    @use_adaptive_flag = false
    events = []
    subscription = Semian.subscribe do |event, _resource, scope, adapter, payload|
      events << [event, scope, adapter, payload] if event == :admission_settled
    end

    admission = nil
    resource.acquire(scope: :connection, adapter: :mysql) { |_protected, token| admission = token.defer! }
    admission.report_failed(TestError.new("boom"))

    assert_equal(1, events.size)
    _event, scope, adapter, payload = events.first
    assert_equal(:connection, scope)
    assert_equal(:mysql, adapter)
    assert_equal(admission.id, payload[:admission])
    assert_equal(:classic, payload[:breaker])
    assert_equal(:failure, payload[:outcome])
  ensure
    Semian.unsubscribe(subscription)
  end

  def test_late_report_falls_back_to_the_admission_scope_and_adapter
    resource = create_dual_resource
    @use_adaptive_flag = false
    events = []
    subscription = Semian.subscribe do |event, _resource, scope, adapter, payload|
      events << [scope, adapter, payload] if event == :admission_settled
    end

    admission = nil
    resource.acquire(scope: :connection, adapter: :mysql) { |_protected, token| admission = token.defer! }
    admission.report_failed(TestError.new("boom"))

    scope, adapter, _payload = events.first
    assert_equal(:connection, scope)
    assert_equal(:mysql, adapter)
  ensure
    Semian.unsubscribe(subscription)
  end

  def test_nested_admissions_route_each_outcome_to_its_own_breaker
    resource = create_dual_resource
    @use_adaptive_flag = false
    inner = Semian.register(
      :test_nested_inner,
      dual_circuit_breaker: true,
      success_threshold: 2,
      error_threshold: 3,
      error_timeout: 5,
      tickets: 5,
      timeout: 0.5,
      exceptions: [TestError],
    )

    outer_admission = inner_admission = nil
    resource.acquire do |_protected, outer_token|
      outer_admission = outer_token
      inner.acquire { |_protected, inner_token| inner_admission = inner_token }
    end

    refute_same(outer_admission, inner_admission)
    assert_equal(:classic, inner_admission.breaker_type)
  ensure
    Semian.destroy(:test_nested_inner)
  end

  def test_concurrent_duplicate_reports_settle_only_once
    resource = create_dual_resource
    @use_adaptive_flag = false
    classic_cb = resource.circuit_breaker.classic_circuit_breaker

    admission = nil
    resource.acquire { |_protected, token| admission = token.defer! }

    threads = 8.times.map do
      Thread.new do
        admission.report_failed(TestError.new("concurrent"))
      end
    end
    threads.each(&:join)

    assert_equal(:failure, admission.state)
    assert_equal(1, classic_cb.instance_variable_get(:@errors).size)
  end

  def test_late_failures_can_open_the_classic_breaker_that_admitted_them
    resource = create_dual_resource
    @use_adaptive_flag = true
    classic_cb = resource.circuit_breaker.classic_circuit_breaker

    # Force every admission through classic regardless of the (adaptive) active mode, by reporting
    # through credentials minted while temporarily selecting classic.
    admissions = 3.times.map do
      @use_adaptive_flag = false
      token = nil
      resource.acquire(scope: :connection, adapter: :mysql) { |_protected, admission_t| token = admission_t.defer! }
      @use_adaptive_flag = true
      token
    end

    admissions.each { |admission| admission.report_failed(TestError.new("late failure")) }

    assert(classic_cb.open?)
    assert_equal(3, classic_cb.instance_variable_get(:@errors).size)
  end

  private

  def create_dual_resource
    Semian.register(
      :test_dual_resource,
      dual_circuit_breaker: true,
      success_threshold: 2,
      error_threshold: 3,
      error_timeout: 5,
      tickets: 5,
      timeout: 0.5,
      exceptions: [TestError],
    )
  end

  class TestError < StandardError
  end
end
