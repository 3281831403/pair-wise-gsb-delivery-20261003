# frozen_string_literal: true

module Parallel
  # Buffers computed results and delivers their completion notifications in the
  # order of the input, while keeping "computed" and "persistently delivered"
  # as separate states.
  #
  # A result stays buffered until its notification was delivered successfully,
  # so a failing notification can be retried without ever re-running the
  # computation. Every delivery ID (the input index) is confirmed exactly once:
  # retrying an already delivered ID immediately returns the stored receipt
  # instead of sending again.
  class OrderedNotifier
    # A successful delivery confirmation. The object returned by the sender is
    # kept as the receipt so callers can inspect the original confirmation.
    Receipt = Struct.new(:id, :item, :result, :confirmation, keyword_init: true)

    # Raised when a buffered-but-not-yet-deliverable ID is retried, because an
    # earlier ID still blocks the head of the buffer.
    class OutOfOrderRedelivery < StandardError
      def initialize(id, expecting)
        super("cannot redeliver ##{id} before ##{expecting} is delivered")
      end
    end

    # Raised when an ID that was never seen (neither buffered nor delivered) is
    # queried or retried.
    class UnknownDelivery < StandardError
      def initialize(id)
        super("unknown delivery id ##{id}")
      end
    end

    # :continue keeps accepting finished results after a failed notification,
    # only blocking the ordered drain at the failing head.
    # :stop shuts down new work after the first failed notification while
    # keeping every computed result and its pending state.
    FAILURE_POLICIES = [:continue, :stop].freeze

    attr_reader :failure_policy, :last_error

    def initialize(failure_policy: :continue, &sender)
      raise ArgumentError, "give a block that performs the delivery" unless sender
      unless FAILURE_POLICIES.include?(failure_policy)
        raise ArgumentError, "failure_policy must be one of #{FAILURE_POLICIES.inspect}"
      end

      @sender = sender
      @failure_policy = failure_policy
      @mutex = Mutex.new
      @buffer = {} # id => [item, result], kept until the delivery is confirmed
      @receipts = {} # id => Receipt, kept for the lifetime of the notifier
      @expecting = 0
      @blocked = false
      @stopped = false
      @last_error = nil
    end

    # Finish hook handed to Parallel.map through the :notifier option.
    # Distinguishes a completed computation from a confirmed delivery: the
    # result is always buffered first, and a sender failure never turns the
    # already computed item into a failed task.
    def call(item, index, result)
      @mutex.synchronize do
        raise UnknownDelivery, index if @buffer.key?(index) || @receipts.key?(index)

        @buffer[index] = [item, result]
        attempt_delivery
      end
    end

    # IDs whose computation finished but whose notification is still pending,
    # in input order.
    def pending
      @mutex.synchronize { @buffer.keys.sort }
    end

    # Number of buffered (not yet confirmed) results. A buffered slot is only
    # released once the notification for that ID has been confirmed.
    def buffered_size
      @mutex.synchronize { @buffer.size }
    end

    # Computed result behind a delivery ID, whether it is still buffered or
    # already delivered.
    def result(id)
      entry(id).last
    end

    # The original input item behind a delivery ID.
    def item(id)
      entry(id).first
    end

    # :delivered once the notification was confirmed, :pending while buffered.
    def status(id)
      @mutex.synchronize do
        return :delivered if @receipts.key?(id)
        return :pending if @buffer.key?(id)

        raise UnknownDelivery, id
      end
    end

    # All known IDs mapped to their current state, in input order.
    def statuses
      @mutex.synchronize do
        (@buffer.keys | @receipts.keys).sort.to_h do |id|
          [id, @receipts.key?(id) ? :delivered : :pending]
        end
      end
    end

    # Stored confirmation for an already delivered ID, or nil while pending.
    def receipt(id)
      @mutex.synchronize do
        @receipts.fetch(id) { raise(UnknownDelivery, id) unless @buffer.key?(id) }
      end
    end

    # Copy of every successful delivery confirmation, keyed by delivery ID.
    def receipts
      @mutex.synchronize { @receipts.dup }
    end

    # Whether the :stop failure policy already shut down new work.
    def stopped?
      @mutex.synchronize { @stopped }
    end

    # Retry pending notifications starting from the head of the buffer.
    #
    # Without an ID this retries the current head. An already delivered ID
    # returns its stored receipt immediately and never sends again. Retrying a
    # buffered ID that is not the head raises OutOfOrderRedelivery.
    def redeliver(id = nil)
      @mutex.synchronize do
        if id
          return @receipts[id] if @receipts.key?(id)
          raise(UnknownDelivery, id) unless @buffer.key?(id)
          raise OutOfOrderRedelivery.new(id, @expecting) unless id == @expecting
        elsif @buffer.empty?
          return
        else
          id = @expecting
        end

        # an explicit retry takes responsibility for the failed head again
        @blocked = false
        attempt_delivery
        @receipts[id]
      end
    end

    private

    def entry(id)
      @mutex.synchronize do
        if @receipts.key?(id)
          receipt = @receipts[id]
          return [receipt.item, receipt.result]
        end
        raise(UnknownDelivery, id) unless @buffer.key?(id)

        @buffer[id]
      end
    end

    # Drain every consecutive buffered result starting at the head. A sender
    # failure blocks further ordered delivery until #redeliver is called.
    def attempt_delivery
      loop do
        return if @blocked
        return unless (item, result = @buffer[@expecting])

        confirmation = @sender.call(item, @expecting, result)
        @buffer.delete(@expecting)
        @receipts[@expecting] = Receipt.new(
          id: @expecting,
          item: item,
          result: result,
          confirmation: confirmation
        )
        @expecting += 1
      rescue StandardError => e
        @last_error = e
        @blocked = true
        @stopped = true if failure_policy == :stop
        return
      end
    end
  end
end
