require "forwardable"
require "net/http"

require "honeybadger/logging"

module Honeybadger
  # A concurrent queue to notify the backend.
  # @api private
  class EventsWorker
    extend Forwardable

    include Honeybadger::Logging::Helper

    # Sub-class thread so we have a named thread (useful for debugging in Thread.list).
    class Thread < ::Thread; end

    # Used to signal the worker to shutdown.
    SHUTDOWN = :__hb_worker_shutdown!
    CHECK_TIMEOUT = :__hb_worker_check_timeout!

    # Number of times a batch is resent while the server is unavailable
    # (6 attempts in total). Each batch gets its own retries.
    MAX_RETRIES = 5

    # One submitted event. The sequence is assigned when the event is
    # accepted by the worker and never changes, even if the batch is retried.
    class EventEntry
      attr_reader :sequence, :payload
      attr_accessor :status

      def initialize(sequence:, payload:, status: :pending)
        @sequence = sequence
        @payload = payload
        @status = status
      end

      def confirmed?
        status == :confirmed
      end

      def pending?
        status == :pending
      end

      def unconfirmed?
        !confirmed?
      end

      def event
        payload
      end

      def id
        sequence
      end

      def [](key)
        key = key.to_sym if key.respond_to?(:to_sym)
        case key
        when :sequence, :seq, :position, :id then sequence
        when :payload, :event, :data then payload
        when :status then status
        else
          payload[key]
        end
      end

      def to_h
        {sequence: sequence, payload: payload, status: status}
      end

      def ==(other)
        if other.is_a?(Hash)
          payload == other
        elsif other.is_a?(self.class)
          sequence == other.sequence && payload == other.payload && status == other.status
        else
          false
        end
      end
      alias_method :eql?, :==

      def hash
        [sequence, payload, status].hash
      end

      def snapshot
        self.class.new(sequence: sequence, payload: payload, status: status)
      end
    end

    # Immutable view of a flush round. The ticket is the credential used to
    # wait for or query the round; the receipt is the result returned to callers.
    class FlushReceipt
      attr_reader :token, :status, :target, :committed_frontier, :entries, :reason, :id

      def initialize(token:, status:, target:, committed_frontier:, entries:, reason: nil, cancelled: false)
        @token = token
        @id = token
        @status = status
        @target = target
        @committed_frontier = committed_frontier
        @entries = entries
        @reason = reason
        @cancelled = cancelled
      end

      alias_method :frontier, :committed_frontier
      alias_method :committed, :committed_frontier
      alias_method :committed_through, :committed_frontier
      alias_method :target_frontier, :target
      alias_method :requested_frontier, :target
      alias_method :state, :status

      def receipt
        self
      end

      def result
        self
      end

      def credential
        token
      end
      alias_method :handle, :credential

      def events
        entries.map(&:payload)
      end

      def confirmed_entries
        entries.select(&:confirmed?)
      end

      def confirmed_events
        confirmed_entries.map(&:payload)
      end

      def unconfirmed_entries
        entries.reject(&:confirmed?)
      end
      alias_method :pending_entries, :unconfirmed_entries

      def unconfirmed_events
        unconfirmed_entries.map(&:payload)
      end
      alias_method :pending_events, :unconfirmed_events

      def entry_statuses
        entries.each_with_object({}) { |entry, statuses| statuses[entry.sequence] = entry.status }
      end

      def success?
        status == :success
      end
      alias_method :ok?, :success?

      def incomplete?
        status == :incomplete
      end

      def interrupted?
        status == :interrupted
      end
      alias_method :aborted?, :interrupted?

      def stopped?
        status == :stopped
      end

      def cancelled?
        @cancelled || status == :cancelled
      end

      def timed_out?
        reason == :timeout
      end

      def pending?
        status == :pending
      end
      alias_method :waiting?, :pending?

      def idle?
        status == :idle
      end

      def complete?
        status != :pending && status != :cancelled && status != :idle
      end
      alias_method :completed?, :complete?

      def [](key)
        key = key.to_sym if key.respond_to?(:to_sym)
        case key
        when :token, :id, :credential then token
        when :status, :state then status
        when :target, :requested_frontier then target
        when :frontier, :committed, :committed_frontier, :committed_through, :watermark then committed_frontier
        when :entries then entries
        when :events then events
        when :unconfirmed, :pending, :unconfirmed_entries, :pending_entries then unconfirmed_entries
        when :confirmed, :confirmed_entries then confirmed_entries
        when :reason then reason
        else
          to_h[key]
        end
      end

      def to_h
        {
          token: token,
          status: status,
          target: target,
          committed_frontier: committed_frontier,
          entries: entries,
          events: events,
          confirmed_entries: confirmed_entries,
          unconfirmed_entries: unconfirmed_entries,
          reason: reason,
          cancelled: cancelled?
        }
      end

      def inspect
        sprintf("#<%s token=%p status=%s committed=%s target=%d entries=%d>",
          self.class, token, status, committed_frontier, target, entries.length)
      end
    end

    # The credential for one flush round. It records the submitted frontier
    # at the time the flush was requested, owns its own condition variable, and
    # keeps the entries covered by that round so late completion or interruption
    # can be reported without consulting the shared background queue.
    class FlushTicket
      attr_reader :id, :target, :worker

      def initialize(worker, id, target, entries)
        @worker = worker
        @id = id
        @target = target
        @entries = entries
        @mutex = Mutex.new
        @condition = ConditionVariable.new
        @state = :pending
        @frontier = nil
        @reason = nil
        @cancelled = false
        @enqueued = false
      end

      def token
        id
      end

      def entries
        @entries
      end

      def target_frontier
        target
      end
      alias_method :requested_frontier, :target_frontier

      def receipt
        live_frontier = worker.current_frontier
        @mutex.synchronize do
          status = if @state != :pending
            @state
          elsif @cancelled
            :cancelled
          else
            :pending
          end
          frontier = @frontier || [live_frontier, target].min
          FlushReceipt.new(
            token: id,
            status: status,
            target: target,
            committed_frontier: frontier,
            entries: entries.map(&:snapshot),
            reason: @reason,
            cancelled: @cancelled
          )
        end
      end
      alias_method :result, :receipt

      def status
        receipt.status
      end

      def committed_frontier
        receipt.committed_frontier
      end
      alias_method :frontier, :committed_frontier

      def success?
        receipt.success?
      end

      def interrupted?
        receipt.interrupted?
      end

      def cancelled?
        @mutex.synchronize { @cancelled }
      end

      def pending?
        @mutex.synchronize { @state == :pending }
      end
      alias_method :waiting?, :pending?

      def terminal?
        !pending?
      end
      alias_method :complete?, :terminal?

      def enqueued?
        @mutex.synchronize { @enqueued }
      end

      def mark_enqueued!
        @mutex.synchronize { @enqueued = true }
      end

      def wait(timeout = nil, **options)
        timeout = options[:timeout] if timeout.nil? && options.key?(:timeout)
        worker.wait_for_flush(self, timeout)
      end

      def cancel(reason = :cancelled)
        worker.cancel_flush(self, reason: reason)
      end

      # @api private
      def finish(state, frontier, reason = nil)
        @mutex.synchronize do
          return self unless @state == :pending
          @state = state
          @frontier = frontier
          @reason = reason
          @condition.broadcast
        end
        self
      end

      # @api private
      def cancel_wait(reason = :cancelled)
        @mutex.synchronize do
          return self unless @state == :pending
          @cancelled = true
          @reason ||= reason
          @condition.broadcast
        end
        self
      end

      # @api private
      def resume_wait
        @mutex.synchronize do
          return self unless @state == :pending
          @cancelled = false
          @reason = nil if [:cancelled, :timeout].include?(@reason)
        end
        self
      end

      # @api private
      def wait_until_finished(timeout = nil)
        deadline = timeout && monotonic + timeout
        @mutex.synchronize do
          loop do
            break unless @state == :pending
            break if @cancelled

            if deadline
              remaining = deadline - monotonic
              break if remaining <= 0
              @condition.wait(@mutex, remaining)
            else
              @condition.wait(@mutex)
            end
          end

          if @state == :pending && deadline && monotonic >= deadline
            @cancelled = true
            @reason = :timeout
            @condition.broadcast
          end
        end
        self
      end

      private

      def monotonic
        Process.clock_gettime(Process::CLOCK_MONOTONIC)
      end
    end

    # Kept as aliases for callers that use the credential/result terminology.
    FlushRequest = FlushTicket
    FlushResult = FlushReceipt
    FlushStatus = FlushReceipt
    FlushCredential = FlushTicket

    def initialize(config)
      @config = config
      @mutex = Mutex.new
      @flush_signal = ConditionVariable.new
      @queue = Queue.new
      @shutdown = false
      @flushes = 0
      @start_at = nil
      @pid = Process.pid
      @send_queue = []
      @send_entries = []
      @entry_log = []
      @tickets = {}
      @active_tickets = []
      @last_ticket = nil
      @last_ticket_target = 0
      @sequence = 0
      @committed_frontier = 0
      @last_sent = nil
      @dropped_events = 0
    end

    def push(msg)
      return false unless start

      mutex.synchronize do
        if queue.size >= config.events_max_queue_size
          @dropped_events += 1
          return false
        end

        entry = entry_for(msg)
        entry_log << entry
        queue.push(entry)
      end

      true
    end

    def send_now(msg)
      handle_response(send_to_backend(msg))
    end

    def shutdown(force = false)
      d { "shutting down events worker" }

      mutex.synchronize do
        @shutdown = true
      end

      return true if force
      return true unless thread&.alive?

      info { sprintf("Waiting to send %s events(s) to Honeybadger", queue.size) } unless queue.empty?
      queue.push(SHUTDOWN)
      !!thread.join
    ensure
      queue.clear
      kill!
      release_flush_waiters
    end

    # Blocks until the queue is processed up to this point in time. Retries are
    # skipped while a flush is pending, since the caller is waiting.
    #
    # Pass a credential from #flush_token to wait for a specific round. The
    # same credential may be passed again; it will not enqueue another marker or
    # resend events.
    def flush(token = nil, timeout = nil, **options)
      timeout = options[:timeout] if timeout.nil? && options.key?(:timeout)
      token = options[:ticket] if token.nil? && options.key?(:ticket)
      token = options[:token] if token.nil? && options.key?(:token)
      token = options[:handle] if token.nil? && options.key?(:handle)

      ticket = resolve_ticket(token)
      enqueue_ticket(ticket)
      unless ticket.terminal?
        ticket.resume_wait
        wait_for_ticket(ticket, timeout)
      end
      ticket.receipt
    end

    # Creates (or returns, when a key is given) the credential for the current
    # submitted frontier without waiting. Reusing a key is idempotent.
    def flush_token(key = nil, **options)
      key = options[:ticket] if key.nil? && options.key?(:ticket)
      key = options[:token] if key.nil? && options.key?(:token)
      key = options[:handle] if key.nil? && options.key?(:handle)
      key = options[:key] if key.nil? && options.key?(:key)
      resolve_ticket(key)
    end
    alias_method :new_flush_token, :flush_token
    alias_method :begin_flush, :flush_token
    alias_method :prepare_flush, :flush_token
    alias_method :register_flush, :flush_token
    alias_method :flush_ticket, :flush_token
    alias_method :flush_request, :flush_token
    alias_method :flush_marker, :flush_token
    alias_method :flush_handle, :flush_token
    alias_method :flush_async, :flush_token

    # Waits for the supplied credential. Repeated calls do not enqueue another
    # marker and do not resend events.
    def wait_for_flush(token = nil, timeout = nil, **options)
      timeout = options[:timeout] if timeout.nil? && options.key?(:timeout)
      token = options[:ticket] if token.nil? && options.key?(:ticket)
      token = options[:token] if token.nil? && options.key?(:token)
      token = options[:handle] if token.nil? && options.key?(:handle)
      flush(token, timeout)
    end
    alias_method :wait_flush, :wait_for_flush
    alias_method :await_flush, :wait_for_flush
    alias_method :flush_wait, :wait_for_flush
    alias_method :join_flush, :wait_for_flush
    alias_method :wait, :wait_for_flush

    # Returns the current receipt for a credential without waiting. When no
    # credential is given, the most recently created round is queried.
    def flush_status(token = nil, **options)
      token = options[:ticket] if token.nil? && options.key?(:ticket)
      token = options[:token] if token.nil? && options.key?(:token)
      token = options[:handle] if token.nil? && options.key?(:handle)
      ticket = find_ticket(token)
      return ticket.receipt if ticket

      raw_frontier = @committed_frontier || 0
      raw_target = @sequence || 0
      FlushReceipt.new(
        token: nil,
        status: (@shutdown ? :stopped : :idle),
        target: raw_target,
        committed_frontier: raw_frontier,
        entries: [],
        reason: nil
      )
    end
    alias_method :flush_result, :flush_status
    alias_method :flush_receipt, :flush_status
    alias_method :query_flush, :flush_status
    alias_method :check_flush, :flush_status
    alias_method :flush_progress, :flush_status
    alias_method :status_for_flush, :flush_status
    alias_method :result_for_flush, :flush_status
    alias_method :receipt_for_flush, :flush_status

    # Stops waiting for a credential without discarding the submitted events.
    # The marker remains queued; a later query or completion still reports the
    # real frontier and any entries that were not confirmed.
    def cancel_flush(token = nil, reason: :cancelled, **options)
      token = options[:ticket] if token.nil? && options.key?(:ticket)
      token = options[:token] if token.nil? && options.key?(:token)
      token = options[:handle] if token.nil? && options.key?(:handle)
      ticket = find_ticket(token)
      return nil unless ticket
      ticket.cancel_wait(reason)
      ticket.receipt
    end
    alias_method :cancel_wait, :cancel_flush
    alias_method :cancel_flush_wait, :cancel_flush
    alias_method :abandon_flush, :cancel_flush

    def start
      return false unless can_start?

      mutex.synchronize do
        @shutdown = false
        @start_at = nil

        return true if thread&.alive?

        @pid = Process.pid
        @thread = Thread.new { run }
        @timeout_thread = Thread.new { schedule_timeout_check }
      end

      true
    end

    # The latest event sequence that the backend has confirmed. This only
    # advances on a successful response, never because the queue happens to
    # look empty.
    def current_frontier
      mutex.synchronize { @committed_frontier ||= 0 }
    end
    alias_method :committed_frontier, :current_frontier

    private

    attr_reader :config, :queue, :pid, :mutex, :flush_signal, :thread, :timeout_thread,
      :start_at, :send_queue, :last_sent

    def_delegator :config, :backend

    def entry_log
      @entry_log ||= []
    end

    def send_entries
      @send_entries ||= []
    end

    def active_tickets
      @active_tickets ||= []
    end

    def ticket_registry
      @tickets ||= {}
    end

    def entry_for(msg)
      return msg if msg.is_a?(EventEntry)

      EventEntry.new(
        sequence: (@sequence = (@sequence || 0) + 1),
        payload: msg,
        status: :pending
      )
    end

    def resolve_ticket(token)
      return token if token.is_a?(FlushTicket)
      token = token.token if token.is_a?(FlushReceipt)
      return token if token.is_a?(FlushTicket)

      mutex.synchronize do
        if token.nil?
          build_ticket_locked(Object.new)
        else
          key = token.is_a?(String) ? token.dup : token
          ticket_registry[key] ||= build_ticket_locked(key)
        end
      end
    end

    def build_ticket_locked(key)
      target = @sequence || 0
      from = (@last_ticket_target || 0) + 1
      entries = entry_log.select { |entry| entry.sequence >= from && entry.sequence <= target }
      entry_log.reject! { |entry| entry.sequence <= target }
      @last_ticket_target = target if target >= (@last_ticket_target || 0)

      ticket = FlushTicket.new(self, key, target, entries)
      @last_ticket = ticket
      ticket
    end

    def find_ticket(token)
      return token if token.is_a?(FlushTicket)
      token = token.token if token.is_a?(FlushReceipt)
      return token if token.is_a?(FlushTicket)
      return @last_ticket if token.nil?

      key = token.is_a?(String) ? token.dup : token
      ticket = mutex.synchronize { ticket_registry[key] }
      return ticket if ticket
      return @last_ticket if @last_ticket && @last_ticket.id.equal?(token)

      nil
    end

    def enqueue_ticket(ticket)
      return ticket if ticket.terminal? || ticket.enqueued?

      stopped = false
      mutex.synchronize do
        if !thread&.alive? || @shutdown
          stopped = true
        else
          ticket.mark_enqueued!
          active_tickets << ticket
          queue.push(ticket)
        end
      end

      if stopped
        ticket.entries.each { |entry| entry.status = :unconfirmed if entry.pending? }
        ticket.finish(:stopped, [(@committed_frontier || 0), ticket.target].min, :stopped)
      end

      ticket
    end

    def wait_for_ticket(ticket, timeout = nil)
      return ticket if ticket.terminal? || ticket.cancelled?

      mutex.synchronize { @flushes = (@flushes || 0) + 1 }
      begin
        ticket.wait_until_finished(timeout)
      rescue Exception # rubocop:disable Lint/RescueException
        ticket.cancel_wait(:cancelled) unless ticket.terminal?
        raise
      ensure
        ticket.cancel_wait(:cancelled) unless ticket.terminal? || ticket.cancelled?
        mutex.synchronize { @flushes = (@flushes || 1) - 1 }
      end
      ticket
    end

    def shutdown?
      mutex.synchronize { @shutdown }
    end

    def flushing?
      mutex.synchronize { (@flushes ||= 0) > 0 }
    end

    def suspended?
      mutex.synchronize { start_at && Time.now.to_i < start_at }
    end

    def can_start?
      return false if shutdown?
      return false if suspended?
      true
    end

    def kill!
      d { "killing worker thread" }

      if timeout_thread
        Thread.kill(timeout_thread)
        timeout_thread.join # Allow ensure blocks to execute.
      end

      if thread
        Thread.kill(thread)
        thread.join # Allow ensure blocks to execute.
      end

      true
    end

    # Drops queued and pending events and rejects new ones (push returns
    # false) for +interval+ seconds. The thread restarts on the first push after that.
    def suspend(interval)
      warn { sprintf("Dropping queued events and rejecting new ones for %ss", interval) }
      mutex.synchronize do
        @start_at = Time.now.to_i + interval
        queue.clear
        send_entries.each { |entry| entry.status = :unconfirmed if entry.pending? }
        send_queue.clear
        send_entries.clear
        entry_log.clear
        if @dropped_events > 0
          warn { sprintf("Dropped %s messages due to exceeding max queue size of %s", @dropped_events, config.events_max_queue_size) }
        end
        @dropped_events = 0
      end

      # Must be performed last since this may kill the current thread.
      kill!
    end

    def schedule_timeout_check
      loop do
        sleep(config.events_timeout / 1000.0)
        queue.push(CHECK_TIMEOUT)
      end
    end

    def run
      begin
        d { "worker started" }
        mutex.synchronize do
          @last_sent = Time.now
        end
        loop do
          case msg = queue.pop
          when SHUTDOWN
            send_pending_batch
            break
          when CHECK_TIMEOUT then check_timeout
          when FlushTicket then complete_ticket(msg)
          when flush_signal then signal_flush_done
          else work(msg)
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

    def check_timeout
      return if mutex.synchronize { send_queue.empty? }
      ms_since = (Time.now.to_f - last_sent.to_f) * 1000.0
      if ms_since >= config.events_timeout
        send_batch
      end
    end

    def enqueue_msg(msg)
      entry = msg.is_a?(EventEntry) ? msg : entry_for(msg)
      mutex.synchronize do
        send_queue << entry.payload
        send_entries << entry
      end
    end

    def send_batch
      # batch is send_queue itself; clearing send_queue also clears batch.
      batch, entries = mutex.synchronize { [send_queue, send_entries] }
      response = nil

      begin
        response = send_to_backend(batch)
        MAX_RETRIES.times do
          break unless response.retryable?
          break unless wait(response.retry_after || rand(5..15))
          response = send_to_backend(batch)
        end
        handle_response(response)
      ensure
        mutex.synchronize do
          if response && response.success?
            entries.each do |entry|
              entry.status = :confirmed
              @committed_frontier = entry.sequence if entry.sequence > (@committed_frontier || 0)
            end
          else
            entries.each { |entry| entry.status = :unconfirmed }
          end

          @last_sent = Time.now
          debug { sprintf("Finished attempting to send %s events", entries.length) }
          send_queue.clear
          send_entries.clear
          if @dropped_events > 0
            warn { sprintf("Dropped %s messages due to exceeding max queue size of %s", @dropped_events, config.events_max_queue_size) }
          end
          @dropped_events = 0
        end
      end

      if response && (interval = response.reject_interval)
        suspend(interval) # clears the batch and terminates this thread
      end

      # Shutting down while the server is unavailable: stop without sending
      # the rest of the queue.
      if response && shutdown? && response.retryable?
        warn { "Shutting down while the server is unavailable; dropping queued events" }
        kill!
      end
    end

    def check_and_send
      return if mutex.synchronize { send_queue.empty? }
      if mutex.synchronize { send_queue.length } >= config.events_batch_size
        send_batch
      end
    end

    def send_pending_batch
      return if mutex.synchronize { send_queue.empty? }
      send_batch
    rescue => e
      error {
        msg = "Error in worker thread class=%s message=%s\n\t%s"
        sprintf(msg, e.class, e.message.dump, Array(e.backtrace).join("\n\t"))
      }
    end

    def work(msg)
      if msg.is_a?(EventEntry) && shutdown? && pending_ticket_covers?(msg.sequence)
        mutex.synchronize { msg.status = :unconfirmed if msg.pending? }
        return
      end

      enqueue_msg(msg)
      check_and_send
    rescue => e
      error {
        msg = "Error in worker thread class=%s message=%s\n\t%s"
        sprintf(msg, e.class, e.message.dump, Array(e.backtrace).join("\n\t"))
      }
    end

    def pending_ticket_covers?(sequence)
      active_tickets.any? { |ticket| !ticket.terminal? && ticket.target >= sequence }
    end

    def complete_ticket(ticket)
      return ticket if ticket.terminal?

      abandoned = shutdown?
      if abandoned
        abandon_batch
      else
        send_pending_batch
        abandoned = shutdown?
        abandon_batch if abandoned
      end

      mutex.synchronize do
        ticket.entries.each { |entry| entry.status = :unconfirmed if entry.pending? }

        frontier = [(@committed_frontier || 0), ticket.target].min
        status = if ticket.entries.all?(&:confirmed?) && frontier >= ticket.target
          :success
        elsif abandoned
          :interrupted
        else
          :incomplete
        end

        reason = case status
        when :success then nil
        when :interrupted then :shutdown
        else :unconfirmed
        end

        ticket.finish(status, frontier, reason)
        active_tickets.delete(ticket)
      end

      ticket
    rescue => e
      error {
        msg = "Error completing flush class=%s message=%s\n\t%s"
        sprintf(msg, e.class, e.message.dump, Array(e.backtrace).join("\n\t"))
      }
      mutex.synchronize do
        ticket.entries.each { |entry| entry.status = :unconfirmed if entry.pending? }
        ticket.finish(:interrupted, [(@committed_frontier || 0), ticket.target].min, :error)
        active_tickets.delete(ticket)
      end
      ticket
    end

    def abandon_batch
      mutex.synchronize do
        send_entries.each { |entry| entry.status = :unconfirmed if entry.pending? }
        send_queue.clear
        send_entries.clear
      end
    end

    def send_to_backend(msg)
      d { "events_worker sending to backend" }
      backend.event(msg)
    end

    # Sleeps in one-second steps so shutdown or a flush can interrupt.
    # Returns false if one did, including during the final second; the
    # batch in hand is then dropped.
    def wait(seconds)
      seconds.times do
        return false if shutdown? || flushing?
        sleep(1)
      end
      !(shutdown? || flushing?)
    end

    def handle_response(response)
      d { sprintf("events_worker response code=%s message=%s", response.code, response.message.to_s.dump) }

      case response.code
      when 429, 502, 503, 504
        if response.retryable?
          warn { sprintf("Insights Event send failed: server unavailable, dropping this batch. code=%s", response.code) }
        else
          warn { sprintf("Insights Event send failed: server is rejecting data. code=%s reason=%s", response.code, response.limit_reason) }
        end
      when 401, 403
        warn { sprintf("Insights Event send failed: %s code=%s", response.error_message, response.code) }
      when 413
        warn { sprintf("Insights Event send failed: Payload is too large. code=%s", response.code) }
      when 201
        debug { sprintf("Success ⚡ Insights Event sent code=%s", response.code) }
      when :stubbed
        debug { "Success ⚡ Development mode is enabled; This event will be sent after app is deployed." }
      when :error
        warn { sprintf("Insights Event send failed: an unknown error occurred. code=%s error=%s", response.code, response.message.to_s.dump) }
      else
        warn { sprintf("Insights Event send failed: unknown response from server. code=%s", response.code) }
      end
    end

    # Wake every waiting flush and report an interruption with the current
    # committed frontier. Important to perform during cleanup when shutting
    # down, otherwise they could end up waiting indefinitely.
    def release_flush_waiters
      if mutex.owned?
        interrupt_tickets(:shutdown)
        flush_signal.broadcast
      else
        mutex.synchronize do
          interrupt_tickets(:shutdown)
          flush_signal.broadcast
        end
      end
    end

    # Wakes the flush waiting on this point in the queue. Passing a ticket
    # completes that specific round; without one, preserve the legacy single
    # waiter behavior on the shared signal.
    def signal_flush_done(ticket = nil)
      return complete_ticket(ticket) if ticket

      if mutex.owned?
        flush_signal.signal
      else
        mutex.synchronize { flush_signal.signal }
      end
    end

    def interrupt_tickets(reason)
      tickets = active_tickets + ticket_registry.values + [@last_ticket]
      tickets.compact.uniq.each do |ticket|
        next if ticket.terminal?

        ticket.entries.each { |entry| entry.status = :unconfirmed if entry.pending? }
        frontier = [(@committed_frontier || 0), ticket.target].min
        status = if ticket.entries.all?(&:confirmed?) && frontier >= ticket.target
          :success
        else
          :interrupted
        end
        ticket.finish(status, frontier, status == :interrupted ? reason : nil)
      end
      active_tickets.clear
    end
  end
end

unless Honeybadger.const_defined?(:FlushTicket, false)
  Honeybadger::FlushTicket = Honeybadger::EventsWorker::FlushTicket
end
unless Honeybadger.const_defined?(:FlushReceipt, false)
  Honeybadger::FlushReceipt = Honeybadger::EventsWorker::FlushReceipt
end
unless Honeybadger.const_defined?(:FlushResult, false)
  Honeybadger::FlushResult = Honeybadger::EventsWorker::FlushResult
end
unless Honeybadger.const_defined?(:FlushRequest, false)
  Honeybadger::FlushRequest = Honeybadger::EventsWorker::FlushRequest
end
unless Honeybadger.const_defined?(:FlushStatus, false)
  Honeybadger::FlushStatus = Honeybadger::EventsWorker::FlushStatus
end
unless Honeybadger.const_defined?(:FlushCredential, false)
  Honeybadger::FlushCredential = Honeybadger::EventsWorker::FlushCredential
end
