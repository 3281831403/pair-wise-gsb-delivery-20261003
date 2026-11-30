# frozen_string_literal: true

module Kafka

  class PendingMessageQueue
    attr_reader :size, :bytesize

    def initialize
      # Guards the message list, its counters and the staging bookkeeping. The
      # lock is never held while enumerating a batch, so a slow or paused batch
      # can't block producers or readers.
      @mutex = Mutex.new
      @staging = false
      @staged_live_messages = nil
      @staged_live_bytesize = 0
      clear
    end

    def write(message)
      bytesize = message.bytesize

      @mutex.synchronize do
        @messages << message
        @size += 1
        @bytesize += bytesize

        # Messages written while a batch is being staged must survive the swap
        # and be appended after the new batch, exactly once.
        if @staging
          @staged_live_messages << message
          @staged_live_bytesize += bytesize
        end
      end

      nil
    end

    def empty?
      @messages.empty?
    end

    def clear
      @mutex.synchronize do
        @messages = []
        @size = 0
        @bytesize = 0

        if @staging
          @staged_live_messages.clear
          @staged_live_bytesize = 0
        end
      end

      nil
    end

    # Replaces the messages in the queue with the given batch.
    #
    # The batch is staged first: while it is being enumerated the queue keeps
    # serving the previous messages as the current queue. The swap only happens
    # once the whole batch has been enumerated and its size and bytesize have
    # been computed, so readers always observe either the complete old state or
    # the complete new state.
    #
    # If the enumeration raises, the queue is left untouched and the original
    # exception is propagated. Messages written while the batch was being staged
    # are kept and appended after the new batch, exactly once.
    #
    # @param messages [Enumerable<PendingMessage>] the new batch. It may be a
    #   one-shot enumerator, which is consumed exactly once, in iteration order.
    # @return [nil]
    def replace(messages)
      staged = []
      staged_size = 0
      staged_bytesize = 0

      @mutex.synchronize do
        @staging = true
        @staged_live_messages = []
        @staged_live_bytesize = 0
      end

      # Enumerate outside the lock: the queue keeps serving the previous
      # messages for the whole duration of the enumeration.
      messages.each do |message|
        staged << message
        staged_size += 1
        staged_bytesize += message.bytesize
      end

      # Swap the fully staged batch in atomically, carrying over any messages
      # written while the enumeration was in progress.
      @mutex.synchronize do
        live_messages = @staged_live_messages

        @messages = staged + live_messages
        @size = staged_size + live_messages.length
        @bytesize = staged_bytesize + @staged_live_bytesize
      end

      nil
    ensure
      @mutex.synchronize do
        @staging = false
        @staged_live_messages = nil
        @staged_live_bytesize = 0
      end
    end

    # Yields each message in the queue.
    #
    # @yieldparam [PendingMessage] message
    # @return [nil]
    def each(&block)
      @messages.each(&block)
    end
  end
end
