require "forwardable"
require "net/http"

require "honeybadger/logging"

module Honeybadger
  # A concurrent queue to notify the backend.
  # @api private
  class Worker
    extend Forwardable

    include Honeybadger::Logging::Helper

    # Sub-class thread so we have a named thread (useful for debugging in Thread.list).
    class Thread < ::Thread; end

    # Used to signal the worker to shutdown.
    SHUTDOWN = :__hb_worker_shutdown!

    # Number of times a notice is resent while the server is unavailable
    # (6 attempts in total). Each notice gets its own retries.
    MAX_RETRIES = 5

    # Explicit admission decision returned by {Worker#admit}. The boolean
    # {Worker#push} wrapper only exposes whether the decision was accepted.
    class AdmissionResult
      attr_reader :status, :reason, :message, :record, :details

      def initialize(status, reason: nil, message: nil, record: nil, details: {})
        @status = status.to_sym
        @reason = (reason || @status).to_sym
        @message = message
        @record = record
        @details = details
      end

      def accepted?
        status == :accepted
      end
      alias received? accepted?

      def capacity_limited?
        status == :capacity
      end
      alias saturated? capacity_limited?
      alias full? capacity_limited?

      def suspended?
        status == :suspended
      end

      def stopping?
        status == :stopping
      end
      alias shutting_down? stopping?

      def rejected?
        !accepted?
      end

      def success?
        accepted?
      end

      def ticket
        record&.ticket
      end

      def delivery
        record&.outcome
      end

      def delivered?
        record&.delivered? || false
      end

      def settled?
        record&.settled? || false
      end

      def to_h
        {
          status: status,
          reason: reason,
          accepted: accepted?,
          ticket: ticket,
          message: message,
          details: details,
          delivery: record&.to_h
        }
      end

      def inspect
        "#<#{self.class} status=#{status.inspect} reason=#{reason.inspect} ticket=#{ticket.inspect}>"
      end

      def self.accepted(record)
        new(:accepted, record: record, message: "data accepted into the worker queue")
      end

      def self.capacity(message, details)
        new(:capacity, reason: details[:reason] || :queue_full, message: message, details: details)
      end

      def self.suspended(message, details)
        new(:suspended, message: message, details: details)
      end

      def self.stopping(message, details)
        new(:stopping, reason: details[:reason] || :stopping, message: message, details: details)
      end
    end

    # Live settlement receipt carried through the queue with an admitted
    # message. The worker updates it after the real backend attempt.
    class AdmissionRecord
      attr_reader :ticket, :message_id, :weight, :generation, :admitted_at
      attr_accessor :outcome, :response_code, :response_success, :error, :finished_at

      def initialize(ticket:, message:, weight:, generation:)
        @ticket = ticket
        @message_id = message.respond_to?(:id) ? message.id : nil
        @weight = weight
        @generation = generation
        @admitted_at = Time.now
        @outcome = :queued
      end

      def mark_processing!
        @outcome = :processing if queued?
      end

      def settle!(outcome, response_code: nil, response_success: nil, error: nil)
        @outcome = outcome.to_sym
        @response_code = response_code
        @response_success = response_success
        @error = error
        @finished_at = Time.now
      end

      def queued?
        outcome == :queued
      end

      def processing?
        outcome == :processing
      end

      def delivered?
        outcome == :delivered
      end

      def failed?
        %i[failed rejected dropped].include?(outcome)
      end

      def dropped?
        outcome == :dropped
      end

      def settled?
        !queued? && !processing?
      end

      def to_h
        {
          ticket: ticket,
          message_id: message_id,
          weight: weight,
          generation: generation,
          outcome: outcome,
          response_code: response_code,
          response_success: response_success,
          error: error,
          admitted_at: admitted_at,
          finished_at: finished_at
        }
      end
    end

    # Versioned admission weight policy. Replacing a policy increments its
    # generation and only affects the next decision; admitted records retain
    # the weight and generation they were accepted with.
    class AdmissionPolicy
      attr_reader :weights, :generation

      def initialize(weights: nil, generation: 0)
        @weights = weights
        @generation = generation
      end

      def updated(weights: nil)
        self.class.new(
          weights: weights.nil? ? @weights : weights,
          generation: @generation + 1
        )
      end

      def weight_for(message)
        raw =
          if @weights.is_a?(Hash)
            key = message.respond_to?(:id) ? message.id : message.object_id
            @weights[key] || @weights[message]
          elsif @weights.respond_to?(:call)
            @weights.call(message)
          elsif message.respond_to?(:admission_weight)
            message.admission_weight
          elsif message.respond_to?(:weight)
            message.weight
          end

        weight = raw.nil? ? 1 : raw.to_i
        weight.positive? ? weight : 1
      end
    end

    # FIFO transport with a separate data budget. Control markers remain in
    # the same ordered queue so stop/flush stay reachable when the data
    # budget is full, but they are excluded from {#size} and weight accounting.
    class AdmissionQueue < ::Queue
      def initialize
        super
        @items = []
        @queue_mutex = Mutex.new
        @queue_condition = ConditionVariable.new
        @data_count = 0
        @weight_used = 0
      end

      def push(item)
        control = control_sentinel?(item)
        weight = control ? 0 : item_weight(item)

        @queue_mutex.synchronize do
          @items << item
          unless control
            @data_count += 1
            @weight_used += weight
          end
          @queue_condition.signal
        end

        item
      end
      alias enq push
      alias << push

      def pop(non_block = false)
        @queue_mutex.synchronize do
          while @items.empty?
            raise ThreadError, "queue empty" if non_block
            @queue_condition.wait(@queue_mutex)
          end

          item = @items.shift
          unless control_sentinel?(item)
            weight = item_weight(item)
            @data_count -= 1 if @data_count.positive?
            @weight_used -= weight if @weight_used >= weight
          end
          item
        end
      end
      alias deq pop
      alias shift pop

      def size
        @queue_mutex.synchronize { @data_count }
      end
      alias data_size size
      alias length size

      def weighted_size
        @queue_mutex.synchronize { @weight_used }
      end

      def empty?
        @queue_mutex.synchronize { @items.empty? }
      end

      def clear
        @queue_mutex.synchronize do
          @items.clear
          @data_count = 0
          @weight_used = 0
          @queue_condition.broadcast
        end
      end

      def control_sentinel?(item)
        item.is_a?(Symbol) || item.is_a?(ConditionVariable)
      end

      private

      def item_weight(item)
        weight =
          if item.respond_to?(:admission_weight)
            item.admission_weight
          elsif item.respond_to?(:weight)
            item.weight
          else
            1
          end

        weight = weight.to_i
        weight.positive? ? weight : 1
      end
    end

    # Carries the original message and its admission receipt through the queue.
    class AdmissionEnvelope
      attr_reader :message, :record, :weight

      def initialize(message, record, weight)
        @message = message
        @record = record
        @weight = weight
      end

      def admission_weight
        @weight
      end

      def id
        @message.respond_to?(:id) ? @message.id : nil
      end
    end

    def initialize(config)
      @config = config
      @mutex = Mutex.new
      @flush_signal = ConditionVariable.new
      @queue = AdmissionQueue.new
      @shutdown = false
      @flushes = 0
      @start_at = nil
      @pid = Process.pid
      @limit_override = nil
      @admission_policy = AdmissionPolicy.new
      @admission_sequence = 0
      @records = {}
      @admission_events = []
      @admission_counts = Hash.new(0)
    end

    # Historical boolean entry point. Returns +true+ only when the message
    # was atomically admitted. Use {#admit} for the explicit outcome.
    def push(msg)
      return false unless start

      decide(msg).accepted?
    end

    # Makes one atomic admission decision and returns an {AdmissionResult}.
    def admit(msg)
      start
      decide(msg)
    end

    # Effective data budget for the next decision.
    def max_queue_size
      @limit_override.nil? ? config.max_queue_size.to_i : @limit_override
    end

    def max_queue_size=(limit)
      update_admission(limit: limit)
    end

    # Updates the limit and/or weight policy. The new values apply only to
    # subsequent decisions; already admitted messages remain committed.
    def update_admission(limit: nil, weights: nil)
      mutex.synchronize do
        @limit_override = limit.to_i unless limit.nil?
        @admission_policy = @admission_policy.updated(weights: weights) unless weights.nil?
      end
      self
    end

    # Ordered observation point for every admission decision.
    def admission_events
      mutex.synchronize { @admission_events.dup }
    end

    # Outcome counts for admission observation.
    def admission_counts
      mutex.synchronize { @admission_counts.dup }
    end

    # Receipts for admitted messages and their current processing state.
    def receipts
      mutex.synchronize { @records.values.dup }
    end

    # Reads a receipt from a result, receipt, envelope, or sequence ticket.
    def receipt_for(ticket)
      sequence =
        case ticket
        when AdmissionResult then ticket.ticket
        when AdmissionRecord then ticket.ticket
        when AdmissionEnvelope then ticket.record.ticket
        when Integer then ticket
        end
      return nil if sequence.nil?

      mutex.synchronize { @records[sequence] }
    end

    # Sends synchronously without retrying.
    def send_now(msg)
      response = notify_backend(msg)
      run_after_notify_hooks(msg, response)
      handle_response(msg, response)
    end

    def shutdown(force = false)
      d { "shutting down worker" }

      mutex.synchronize do
        @shutdown = true
      end

      return true if force
      return true unless thread&.alive?

      info { sprintf("Waiting to report %s error(s) to Honeybadger", queue.size) } unless queue.empty?

      # Control marker uses the ordered transport and bypasses the data
      # budget, so it is delivered even when data fills the limit.
      queue.push(SHUTDOWN)
      !!thread.join
    ensure
      queue.clear
      settle_pending_records(:dropped)
      kill!
    end

    # Blocks until queue is processed up to this point in time. Retries are
    # skipped while a flush is pending, since the caller is waiting.
    def flush
      mutex.synchronize do
        if thread&.alive?
          @flushes += 1
          queue.push(flush_signal)
          begin
            flush_signal.wait(mutex)
          ensure
            @flushes -= 1
          end
        end
      end
    end

    def start
      mutex.synchronize do
        return false if @shutdown
        return false if suspended_locked?

        @shutdown = false
        @start_at = nil

        return true if thread&.alive?

        @pid = Process.pid
        @thread = Thread.new { run }
      end

      true
    end

    private

    attr_reader :config, :queue, :pid, :mutex, :flush_signal, :thread, :start_at,
      :admission_policy

    def_delegator :config, :backend

    def decide(msg)
      result = mutex.synchronize { decide_locked(msg) }
      warn { result.message } if result.capacity_limited? && result.message
      result
    end

    # The caller holds @mutex. State checks, budget reservation and enqueue
    # are one critical section, eliminating the check-then-push race.
    def decide_locked(msg)
      if @shutdown
        return record_decision(AdmissionResult.stopping(
          "Unable to admit error; worker is shutting down. id=#{message_id(msg)}",
          { reason: :shutdown }
        ))
      end

      if suspended_locked?
        return record_decision(AdmissionResult.suspended(
          sprintf("Unable to report error; connection is suspended until %s. id=%s", @start_at, message_id(msg)),
          { reason: :suspended, resume_at: @start_at }
        ))
      end

      limit = max_queue_size
      weight = admission_policy.weight_for(msg)
      used = queue.size
      weighted_used = queue.respond_to?(:weighted_size) ? queue.weighted_size : used

      if used >= limit
        return capacity_rejection(
          msg, limit, used, weight, :queue_full,
          sprintf("Unable to report error; reached max queue size of %s. id=%s", used, message_id(msg))
        )
      end

      if queue.respond_to?(:weighted_size) && weighted_used + weight > limit
        return capacity_rejection(
          msg, limit, weighted_used, weight, :weight_budget,
          sprintf(
            "Unable to report error; admission weight %s exceeds budget %s (used %s). id=%s",
            weight, limit, weighted_used, message_id(msg)
          )
        )
      end

      @admission_sequence += 1
      ticket = @admission_sequence
      record = AdmissionRecord.new(
        ticket: ticket,
        message: msg,
        weight: weight,
        generation: admission_policy.generation
      )
      envelope = AdmissionEnvelope.new(msg, record, weight)
      queue.push(envelope)
      @records[ticket] = record
      record_decision(AdmissionResult.accepted(record))
    end

    def capacity_rejection(msg, limit, used, weight, reason, message)
      record_decision(AdmissionResult.capacity(message, {
        reason: reason,
        limit: limit,
        used: used,
        weight: weight,
        generation: admission_policy.generation,
        message_id: message_id(msg)
      }))
    end

    def record_decision(result)
      @admission_events << result
      @admission_counts[result.status] += 1
      result
    end

    def settle_pending_records(outcome)
      mutex.synchronize do
        @records.each_value { |record| record.settle!(outcome) unless record.settled? }
      end
    end

    def message_id(msg)
      msg.respond_to?(:id) ? msg.id : nil
    end

    def shutdown?
      mutex.synchronize { @shutdown }
    end

    def flushing?
      mutex.synchronize { @flushes > 0 }
    end

    def suspended?
      mutex.synchronize { suspended_locked? }
    end

    def suspended_locked?
      !!@start_at && Time.now.to_i < @start_at
    end

    def can_start?
      return false if shutdown?
      return false if suspended?
      true
    end

    def kill!
      d { "killing worker thread" }

      if thread
        Thread.kill(thread)
        thread.join # Allow ensure blocks to execute.
      end

      true
    end

    # Drops queued notices and rejects new ones (push returns false) for
    # +interval+ seconds. The thread restarts on the first push after that.
    def suspend(interval)
      warn { sprintf("Dropping queued errors and rejecting new ones for %ss", interval) }
      mutex.synchronize do
        @start_at = Time.now.to_i + interval
        queue.clear
        @records.each_value { |record| record.settle!(:dropped) unless record.settled? }
      end

      # Must be performed last since this may kill the current thread.
      kill!
    end

    def run
      begin
        d { "worker started" }
        loop do
          item = queue.pop
          case item
          when SHUTDOWN then break
          when flush_signal then signal_flush_done
          when AdmissionEnvelope then process_admitted(item)
          else work(item)
          end
        end
      ensure
        d { "stopping worker" }
      end
    rescue => e
      error {
        msg = "Error in worker thread (shutting down) class=%s message=%s\n\t%s"
        sprintf(msg, e.class, e.message.dump, Array(e.backtrace).join("\n\t"))
      }
    ensure
      release_flush_waiters
    end

    def process_admitted(envelope)
      envelope.record.mark_processing!
      work(envelope.message, envelope.record)
    end

    def work(msg, record = nil)
      record&.mark_processing!
      response = notify_backend(msg)
      MAX_RETRIES.times do
        break unless response.retryable?
        break unless wait(response.retry_after || rand(5..15))
        response = notify_backend(msg)
      end
      run_after_notify_hooks(msg, response)
      handle_response(msg, response)
      settle_record(record, response)

      if (interval = response.reject_interval)
        suspend(interval) # terminates this thread
      end

      # Shutting down while the server is unavailable: stop without sending
      # the rest of the queue.
      if shutdown? && response.retryable?
        warn { "Shutting down while the server is unavailable; dropping queued errors" }
        kill!
      end
    rescue => e
      if record && !record.settled?
        record.settle!(:failed, error: "#{e.class}: #{e.message}")
      end
      error {
        msg = "Error in worker thread class=%s message=%s\n\t%s"
        sprintf(msg, e.class, e.message.dump, Array(e.backtrace).join("\n\t"))
      }
    end

    def settle_record(record, response)
      return unless record

      if response.success?
        record.settle!(:delivered, response_code: response.code, response_success: true)
      else
        record.settle!(
          :failed,
          response_code: response.code,
          response_success: false,
          error: response.error_message
        )
      end
    end

    def notify_backend(payload)
      d { sprintf("worker notifying backend id=%s", payload.id) }
      backend.notify(:notices, payload)
    end

    def run_after_notify_hooks(msg, response)
      config.after_notify_hooks.each do |hook|
        with_error_handling { hook.call(msg, response) }
      end
    end

    def with_error_handling
      yield
    rescue => ex
      error {
        msg = "Rescued an error in an after notify hook class=%s message=%s\n\t%s"
        sprintf(msg, ex.class, ex.message.dump, Array(ex.backtrace).join("\n\t"))
      }
    end

    # Sleeps in one-second steps so shutdown or a flush can interrupt.
    # Returns false if one did, including during the final second; the
    # payload in hand is then dropped.
    def wait(seconds)
      seconds.times do
        return false if shutdown? || flushing?
        sleep(1)
      end
      !(shutdown? || flushing?)
    end

    def handle_response(msg, response)
      d { sprintf("worker response id=%s code=%s message=%s", msg.id, response.code, response.message.to_s.dump) }

      case response.code
      when 429, 502, 503, 504
        if response.retryable?
          warn { sprintf("Error report failed: server unavailable, giving up on this error. id=%s code=%s", msg.id, response.code) }
        else
          warn { sprintf("Error report failed: server is rejecting data. id=%s code=%s reason=%s", msg.id, response.code, response.limit_reason) }
        end
      when 401, 403
        warn { sprintf("Error report failed: %s id=%s code=%s", response.error_message, msg.id, response.code) }
      when 413
        warn { sprintf("Error report failed: Payload is too large. id=%s code=%s", msg.id, response.code) }
      when 201
        host = config.get(:"connection.ui_host")
        info { sprintf("Success ⚡ https://%s/notice/%s id=%s code=%s", host, msg.id, msg.id, response.code) }
      when :stubbed
        debug { sprintf("Success ⚡ Development mode is enabled; this error will be reported if it occurs after you deploy your app. id=%s", msg.id) }
      when :error
        warn { sprintf("Error report failed: an unknown error occurred. code=%s error=%s", response.code, response.message.to_s.dump) }
      else
        warn { sprintf("Error report failed: unknown response from server. code=%s", response.code) }
      end
    end

    # Wake every waiting flush. Important to perform during cleanup when
    # shutting down, otherwise they could end up waiting indefinitely.
    def release_flush_waiters
      if mutex.owned?
        flush_signal.broadcast
      else
        mutex.synchronize { flush_signal.broadcast }
      end
    end

    # Wakes the flush waiting on this point in the queue.
    def signal_flush_done
      if mutex.owned?
        flush_signal.signal
      else
        mutex.synchronize { flush_signal.signal }
      end
    end
  end
end
