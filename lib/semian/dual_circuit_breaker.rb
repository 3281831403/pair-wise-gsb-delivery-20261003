# frozen_string_literal: true

module Semian
  # An Admission is the credential handed out when a DualCircuitBreaker lets a request through.
  #
  # It remembers which of the two sibling breakers made the admission decision, together with the
  # scope and adapter of the call. Adapters that learn the outcome of an I/O operation later (for
  # example from an asynchronous callback) can bring the credential back and report the result on
  # the exact decision that admitted the work, even if the active breaker has since switched.
  #
  # Each admission settles at most once: the first success or failure report wins, and any repeated
  # delivery of the same credential is a no-op.
  class Admission
    attr_reader :id, :selected_breaker, :breaker_type, :scope, :adapter, :parent, :state

    def initialize(id:, dual_breaker:, selected_breaker:, breaker_type:, scope:, adapter:, parent:)
      @id = id
      @dual_breaker = dual_breaker
      @selected_breaker = selected_breaker
      @breaker_type = breaker_type
      @scope = scope
      @adapter = adapter
      @parent = parent
      @lock = Mutex.new
      @state = :open
      @deferred = false
    end

    # Defer the automatic success that would otherwise settle the admission when its acquire block
    # returns normally. The caller takes ownership of the outcome and settles it later through
    # #report_success / #report_failure. A failure raised inside the block still settles immediately.
    def defer!
      @lock.synchronize { @deferred = true unless settled? }
      self
    end

    def deferred?
      @deferred
    end

    def settled?
      @state != :open
    end

    def report_failure(error, scope: nil, adapter: nil)
      @dual_breaker.record_failure(
        self,
        error,
        scope: scope.nil? ? @scope : scope,
        adapter: adapter.nil? ? @adapter : adapter,
      )
    end

    alias_method :mark_failed, :report_failure
    alias_method :report_failed, :report_failure

    def report_success(scope: nil, adapter: nil)
      @dual_breaker.record_success(
        self,
        scope: scope.nil? ? @scope : scope,
        adapter: adapter.nil? ? @adapter : adapter,
      )
    end

    alias_method :mark_success, :report_success
    alias_method :report_succeeded, :report_success

    # Atomically claim the single outcome of this admission. Returns false if it already settled.
    def settle!(outcome)
      @lock.synchronize do
        return false unless @state == :open

        @state = outcome
        true
      end
    end
  end

  # DualCircuitBreaker wraps both classic and adaptive circuit breakers,
  # allowing runtime switching between them via a callable that determines which to use.
  class DualCircuitBreaker
    include CircuitBreakerBehaviour

    # Fiber-local handle to the innermost admission whose acquire block is currently running.
    # Admissions chain through Admission#parent so nested acquisitions of other dual breakers work.
    CURRENT_ADMISSION = :semian_dual_circuit_breaker_current_admission

    # Routes the synchronous marks made from inside an acquire block to the admission that owns the
    # running request, instead of whatever breaker happens to be active when the mark runs.
    module ChildRouting
      attr_accessor :sibling

      def mark_failed(error, scope: nil, adapter: nil)
        admission = DualCircuitBreaker.current_admission_for(self)
        return admission.report_failure(error, scope: scope, adapter: adapter) if admission

        apply_failure!(error, scope: scope, adapter: adapter)
      end

      def mark_success(scope: nil, adapter: nil)
        admission = DualCircuitBreaker.current_admission_for(self)
        if admission
          # A deferred admission hands the outcome to the caller, so the automatic success of a
          # normally-returning block is suppressed and only an explicit late report settles it.
          return if admission.deferred?

          return admission.report_success(scope: scope, adapter: adapter)
        end

        apply_success!(scope: scope, adapter: adapter)
      end
    end

    class ChildClassicCircuitBreaker < CircuitBreaker
      # Bind the original breaker implementations before ChildRouting overrides the public marks.
      alias_method :apply_failure!, :mark_failed
      alias_method :apply_success!, :mark_success
      include ChildRouting
    end

    class ChildAdaptiveCircuitBreaker < AdaptiveCircuitBreaker
      alias_method :apply_failure!, :mark_failed
      alias_method :apply_success!, :mark_success
      include ChildRouting
    end

    attr_reader :classic_circuit_breaker, :adaptive_circuit_breaker, :active_circuit_breaker

    # use_adaptive should be a callable (Proc/lambda) that returns true/false
    # to determine which circuit breaker to use. If it returns true, use adaptive.
    def initialize(name:, classic_circuit_breaker:, adaptive_circuit_breaker:)
      initialize_behaviour(name: name)

      @classic_circuit_breaker = classic_circuit_breaker
      @adaptive_circuit_breaker = adaptive_circuit_breaker

      @classic_circuit_breaker.sibling = @adaptive_circuit_breaker
      @adaptive_circuit_breaker.sibling = @classic_circuit_breaker

      @active_circuit_breaker = @classic_circuit_breaker
      @admission_lock = Mutex.new
      @admission_sequence = 0
    end

    def self.adaptive_circuit_breaker_selector(selector) # rubocop:disable Style/ClassMethodsDefinitions
      @@adaptive_circuit_breaker_selector = selector # rubocop:disable Style/ClassVars
    end

    def active_breaker_type
      @active_circuit_breaker.is_a?(Semian::AdaptiveCircuitBreaker) ? :adaptive : :classic
    end

    # Returns the innermost running admission that was admitted by `breaker`, if any.
    def self.current_admission_for(breaker)
      admission = Thread.current[CURRENT_ADMISSION]
      while admission
        return admission if admission.selected_breaker.equal?(breaker)

        admission = admission.parent
      end
      nil
    end

    def acquire(resource = nil, scope: nil, adapter: nil, &block)
      update_active_breaker(resource)
      selected = @active_circuit_breaker
      admission = build_admission(selected, scope, adapter)

      previous = Thread.current[CURRENT_ADMISSION]
      Thread.current[CURRENT_ADMISSION] = admission
      begin
        selected.acquire(resource, scope: scope, adapter: adapter) do |yielded_resource|
          block.call(yielded_resource, admission)
        end
      ensure
        Thread.current[CURRENT_ADMISSION] = previous
      end
    end

    def open?
      @active_circuit_breaker.open?
    end

    def closed?
      @active_circuit_breaker.closed?
    end

    def half_open?
      @active_circuit_breaker.half_open?
    end

    def request_allowed?
      @active_circuit_breaker.request_allowed?
    end

    # Legacy, credential-free reporting. Kept for callers that never received an Admission: the
    # report is attributed to the currently active breaker and mirrored to its sibling, matching the
    # original dual-breaker contract. New code should hold the Admission and report through it.
    def mark_failed(error, scope: nil, adapter: nil)
      active = @active_circuit_breaker
      return unless active

      active.apply_failure!(error, scope: scope, adapter: adapter)
      active.sibling&.apply_failure!(error, scope: scope, adapter: adapter)
    end

    def mark_success(scope: nil, adapter: nil)
      active = @active_circuit_breaker
      return unless active

      active.apply_success!(scope: scope, adapter: adapter)
      active.sibling&.apply_success!(scope: scope, adapter: adapter)
    end

    # Settles an admitted request as failed on the breaker that originally admitted it. Called by
    # Admission#report_failure; the active breaker at report time is deliberately ignored.
    def record_failure(admission, error, scope: nil, adapter: nil)
      claimed = @admission_lock.synchronize { admission.settle!(:failure) }
      return admission unless claimed

      admission.selected_breaker.apply_failure!(error, scope: scope, adapter: adapter)
      notify_admission_settled(admission, :failure, scope, adapter)
      admission
    end

    # Settles an admitted request as successful. The automatic in-block success of a deferred
    # admission is suppressed by ChildRouting, so only an explicit report reaches this method.
    def record_success(admission, scope: nil, adapter: nil)
      claimed = @admission_lock.synchronize { admission.settle!(:success) }
      return admission unless claimed

      admission.selected_breaker.apply_success!(scope: scope, adapter: adapter)
      notify_admission_settled(admission, :success, scope, adapter)
      admission
    end

    def stop
      @adaptive_circuit_breaker&.stop
    end

    def reset(scope: nil, adapter: nil)
      @classic_circuit_breaker&.reset(scope:, adapter:)
      @adaptive_circuit_breaker&.reset(scope:, adapter:)
    end

    def destroy
      @classic_circuit_breaker&.destroy
      @adaptive_circuit_breaker&.destroy
    end

    def in_use?
      @classic_circuit_breaker&.in_use? || @adaptive_circuit_breaker&.in_use?
    end

    def last_error
      @active_circuit_breaker.last_error
    end

    def metrics
      {
        active: active_breaker_type,
        classic: classic_metrics,
        adaptive: adaptive_metrics,
      }
    end

    private

    def update_active_breaker(resource)
      # NOTE: This assignment is not thread-safe, but this is acceptable for now:
      # - Each request gets its own decision based on the selector at that moment
      # - The worst case is a brief inconsistency where a thread reads a stale value,
      #    which just means it uses the previous circuit breaker type for that one request.
      # The Admission returned for the request pins its outcome regardless of later switches.
      old_type = active_breaker_type
      @active_circuit_breaker = get_active_circuit_breaker(resource)
      return unless old_type != active_breaker_type

      Semian.notify(:circuit_breaker_mode_change, self, nil, nil, old_mode: old_type, new_mode: active_breaker_type)
    end

    def build_admission(selected, scope, adapter)
      id = @admission_lock.synchronize { @admission_sequence += 1 }
      Admission.new(
        id: id,
        dual_breaker: self,
        selected_breaker: selected,
        breaker_type: selected.equal?(@adaptive_circuit_breaker) ? :adaptive : :classic,
        scope: scope,
        adapter: adapter,
        parent: Thread.current[CURRENT_ADMISSION],
      )
    end

    def notify_admission_settled(admission, outcome, scope, adapter)
      Semian.notify(
        :admission_settled,
        self,
        scope,
        adapter,
        admission: admission.id,
        breaker: admission.breaker_type,
        outcome: outcome,
      )
    end

    def classic_metrics
      return {} unless @classic_circuit_breaker

      {
        state: @classic_circuit_breaker.state&.value,
        open: @classic_circuit_breaker.open?,
        closed: @classic_circuit_breaker.closed?,
        half_open: @classic_circuit_breaker.half_open?,
      }
    end

    def adaptive_metrics
      return {} unless @adaptive_circuit_breaker

      @adaptive_circuit_breaker.metrics.merge(
        open: @adaptive_circuit_breaker.open?,
        closed: @adaptive_circuit_breaker.closed?,
        half_open: @adaptive_circuit_breaker.half_open?,
      )
    end

    def get_active_circuit_breaker(resource)
      if use_adaptive?(resource)
        @adaptive_circuit_breaker
      else
        @classic_circuit_breaker
      end
    end

    def use_adaptive?(resource = nil)
      return false unless defined?(@@adaptive_circuit_breaker_selector)

      @@adaptive_circuit_breaker_selector.call(resource)
    rescue => e
      Semian.logger&.warn("[#{@name}] use_adaptive check failed: #{e.message}. Defaulting to classic circuit breaker.")
      false
    end
  end
end
