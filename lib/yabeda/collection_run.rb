# frozen_string_literal: true

module Yabeda
  # Outcome of evaluating a single collector block within a collection run
  class CollectorResult
    # @param collector [Proc] the evaluated collector block
    # @param index [Integer] zero-based position of the collector within the run snapshot
    def initialize(collector:, index:)
      @collector = collector
      @index = index
      @status = :pending
      @error = nil
      @debug_error = nil
      @duration = nil
    end

    # @return [Proc] the evaluated collector block
    attr_reader :collector

    # @return [Integer] zero-based position of the collector within the run snapshot
    attr_reader :index

    # @return [Symbol] one of +:completed+, +:failed+, +:skipped+ (never executed, e.g. strict mode stopped earlier)
    attr_reader :status

    # @return [Exception, nil] the original exception raised by the collector block (kept untouched, no re-wrapping)
    attr_reader :error

    # @return [Exception, nil] the original exception raised while reporting debug timing, if any
    attr_reader :debug_error

    # @return [Float, nil] wall-clock seconds spent inside the collector block in debug mode
    attr_reader :duration

    # @return [Array<String, Integer>, nil] file and line where the collector block was registered
    def source_location
      collector.source_location
    end

    def completed?
      status == :completed
    end

    def failed?
      status == :failed
    end

    # @return [Boolean] whether the collector block was never invoked in this run
    def skipped?
      status == :skipped
    end

    # @return [Boolean] whether the collector block itself raised (debug reporting errors don't count)
    def error?
      !error.nil?
    end

    # @return [Boolean] whether anything (the block itself or debug reporting) went wrong
    def problem?
      error? || !debug_error.nil?
    end

    # @api private
    def mark_completed(duration: nil)
      @status = :completed
      @duration = duration
      self
    end

    # @api private
    def mark_failed(error, duration: nil)
      @status = :failed
      @error = error
      @duration = duration
      self
    end

    # @api private
    def record_debug_error(error)
      @debug_error = error
      self
    end

    # @api private
    def mark_skipped
      @status = :skipped
      self
    end
  end

  # Traceable report of a single +Yabeda.collect!+ invocation.
  #
  # Holds the immutable snapshot of collectors that entered this run, the per-collector outcomes,
  # and distinguishes collectors that were never executed from those that completed or failed.
  class CollectionRun
    # @param collectors [Array<Proc>] snapshot of collector blocks participating in this run
    # @param continue_on_error [Boolean] whether the run keeps going after a collector fails
    # @param debug [Boolean] whether debug timing is collected
    def initialize(collectors:, continue_on_error:, debug:)
      @id = self.class.next_id
      @name = "collect-#{@id}"
      @snapshot = collectors.freeze
      @continue_on_error = continue_on_error
      @debug = debug
      @results = collectors.each_with_index.map do |collector, index|
        CollectorResult.new(collector: collector, index: index)
      end
      @stopped_early = false
    end

    # @return [Integer] process-unique sequence number of this collection run
    attr_reader :id

    # @return [String] human-readable unique identifier usable for tags and logs
    attr_reader :name

    # @return [Array<Proc>] frozen snapshot of collectors that entered this run
    attr_reader :snapshot

    # @return [Array<CollectorResult>] results in the same order as the snapshot
    attr_reader :results

    # @return [Boolean] whether the run was configured to continue after collector failures
    def continue_on_error?
      @continue_on_error
    end

    # @return [Boolean] whether debug timing was enabled for this run
    def debug?
      @debug
    end

    # @return [Boolean] whether strict mode stopped the run before every snapshot collector was executed
    def stopped_early?
      @stopped_early
    end

    # @return [Array<CollectorResult>] results of collectors whose block was actually invoked
    def executed
      results.reject(&:skipped?)
    end

    # @return [Array<CollectorResult>] results of collectors whose block raised
    def failures
      results.select(&:error?)
    end

    # @return [Array<CollectorResult>] results whose block completed without raising (debug errors may still present)
    def completed
      results.select(&:completed?)
    end

    # @return [Array<CollectorResult>] results of collectors never invoked in this run
    def skipped
      results.select(&:skipped?)
    end

    # @return [Array<Exception>] original exceptions raised by collector blocks, in trigger order
    def errors
      failures.map(&:error)
    end

    # @return [Array<Exception>] original exceptions raised by debug reporting, in trigger order
    def debug_errors
      results.map(&:debug_error).compact
    end

    # @return [Boolean] whether any collector block failed
    def failed?
      failures.any?
    end

    # @return [Boolean] whether any problem (block failure or debug reporting failure) was recorded
    def problem?
      results.any?(&:problem?)
    end

    # @return [Boolean] whether every snapshot collector completed its block without raising
    def success?
      !failed? && results.all?(&:completed?)
    end

    # @api private
    def result_for(collector)
      results.find { |result| result.collector.equal?(collector) }
    end

    # Evaluates a single collector and records its outcome on the matching result.
    # Collector block failures and debug reporting failures are tracked separately so that
    # timing instrumentation can never hide the real error or fabricate a completion.
    # @api private
    # @param collector [Proc] the collector block to evaluate
    # @param debug [Boolean] whether to measure and report block timing
    # @param debug_reporter [#call] callback used to report the measured duration
    # @return [CollectorResult] the updated result for the collector
    def run(collector, debug:, debug_reporter:)
      result = result_for(collector)
      starting = Process.clock_gettime(Process::CLOCK_MONOTONIC)

      begin
        collector.call
      rescue StandardError => e
        return result.mark_failed(e, duration: Process.clock_gettime(Process::CLOCK_MONOTONIC) - starting)
      end

      duration = Process.clock_gettime(Process::CLOCK_MONOTONIC) - starting
      record_debug_timing(result, collector, duration, debug_reporter) if debug
      result.mark_completed(duration: debug ? duration : nil)
    end

    # @api private
    def mark_stopped_early!
      @stopped_early = true
      results.each do |result|
        result.mark_skipped if result.status == :pending
      end
      self
    end

    # Applies strict vs continue semantics after a collector was evaluated.
    # In strict mode a collector failure marks the rest as skipped and raises with the original error as cause;
    # a debug-only failure raises without changing the successful outcome. Continue mode never raises.
    # @api private
    def enforce_mode!(collector, result)
      if result.error?
        return if continue_on_error?

        mark_stopped_early!
        raise Yabeda::CollectorError.new(collector, result.error, run: self), cause: result.error
      end

      return if result.debug_error.nil? || continue_on_error?

      raise Yabeda::DebugReportError.new(collector, result.debug_error, run: self), cause: result.debug_error
    end

    private

    # Reports debug timing without letting reporter errors overwrite the successful collector outcome
    def record_debug_timing(result, collector, duration, debug_reporter)
      debug_reporter.call(collector, duration)
    rescue StandardError => e
      result.record_debug_error(e)
    end

    class << self
      # @api private
      def next_id
        @mutex ||= Mutex.new
        @mutex.synchronize { @counter = (@counter || 0).next }
      end

      # Forget generated run identifiers. For testing purposes.
      # @api private
      def reset!
        @mutex&.synchronize { @counter = 0 }
      end
    end
  end
end
