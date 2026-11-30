# frozen_string_literal: true

require "kafka/protocol/message"

module Kafka

  # Buffers messages for specific topics/partitions.
  #
  # The buffer has two kinds of readers:
  #
  # * The producer, which extracts whole partitions with {#each_batch} in order
  #   to send them, and clears them with {#clear_messages} once they have been
  #   acknowledged.
  # * Diagnostics tooling, which inspects the pending messages through {#each},
  #   {#messages_for}, {#to_h} or {#snapshot} without ever triggering a
  #   delivery.
  #
  # Reads never modify the buffer: querying a partition that hasn't been
  # written to returns an empty collection instead of creating an entry, so
  # the producer can't mistake a lookup for a pending batch. In addition, all
  # reads return copies of the buffered records. Filtering or mutating the
  # returned collection — including mutable values on the records themselves —
  # therefore cannot leak back into the queue that is about to be sent.
  #
  # Use {#snapshot} to retain a point-in-time copy of the whole buffer. The
  # snapshot is fully independent from the live buffer: writes, retries and
  # clears that happen afterwards are not visible in it.
  class MessageBuffer
    include Enumerable

    attr_reader :size, :bytesize

    def initialize
      @buffer = {}
      @size = 0
      @bytesize = 0
    end

    def write(value:, key:, topic:, partition:, create_time: Time.now, headers: {})
      message = Protocol::Record.new(key: key, value: value, create_time: create_time, headers: headers)

      buffer_for(topic, partition) << message

      @size += 1
      @bytesize += message.bytesize
    end

    def concat(messages, topic:, partition:)
      # An empty batch has nothing to send; adding it would create a phantom
      # partition that the producer could mistake for pending messages.
      return if messages.empty?

      buffer_for(topic, partition).concat(messages)

      @size += messages.count
      @bytesize += messages.map(&:bytesize).reduce(0, :+)
    end

    # Returns an independent, point-in-time copy of the buffer.
    #
    # The snapshot keeps showing the messages that were buffered when it was
    # taken, even if the sender extracts them, later messages are enqueued or
    # failed messages are retried. Reading or mutating the snapshot never
    # affects the live buffer and never triggers a delivery.
    #
    # @return [MessageBuffer]
    def snapshot
      dup
    end

    # Returns a copy of the buffered messages, grouped by topic and partition.
    #
    # @return [Hash{String => Hash{Integer => Array}}]
    def to_h
      copy_of(@buffer)
    end

    def empty?
      @size.zero?
    end

    # Yields each non-empty topic/partition along with a copy of its pending
    # messages.
    #
    # The yielded arrays and records are copies: removing entries from an
    # array, filtering it or mutating a record does not change the messages
    # that will be sent.
    #
    # @yieldparam topic [String]
    # @yieldparam partition [Integer]
    # @yieldparam messages [Array]
    # @return [Enumerator, nil]
    def each
      return enum_for(:each) unless block_given?

      @buffer.each do |topic, messages_for_topic|
        messages_for_topic.each do |partition, messages_for_partition|
          next if messages_for_partition.empty?

          yield topic, partition, copy_of_messages(messages_for_partition)
        end
      end
    end

    # Yields each non-empty topic/partition along with its live messages.
    #
    # This is the extraction path used by the producer: the yielded array
    # holds the exact records that are waiting to be sent, so acknowledging a
    # partition and clearing it keeps operating on the same objects that were
    # enqueued. Callers must not retain or mutate the yielded array — use
    # {#each} or {#messages_for} for read-only inspection.
    #
    # @api private
    # @yieldparam topic [String]
    # @yieldparam partition [Integer]
    # @yieldparam messages [Array]
    # @return [Enumerator, nil]
    def each_batch
      return enum_for(:each_batch) unless block_given?

      @buffer.each do |topic, messages_for_topic|
        messages_for_topic.each do |partition, messages_for_partition|
          next if messages_for_partition.empty?

          yield topic, partition, messages_for_partition
        end
      end
    end

    # Clears buffered messages for the given topic and partition.
    #
    # @param topic [String] the name of the topic.
    # @param partition [Integer] the partition id.
    #
    # @return [nil]
    def clear_messages(topic:, partition:)
      return unless @buffer.key?(topic) && @buffer[topic].key?(partition)

      @size -= @buffer[topic][partition].count
      @bytesize -= @buffer[topic][partition].map(&:bytesize).reduce(0, :+)

      @buffer[topic].delete(partition)
      @buffer.delete(topic) if @buffer[topic].empty?
    end

    # Returns a copy of the pending messages for the given topic/partition.
    #
    # Querying a partition that hasn't been written to returns an empty array
    # and does not add an entry to the buffer.
    #
    # @param topic [String] the name of the topic.
    # @param partition [Integer] the partition id.
    #
    # @return [Array]
    def messages_for(topic:, partition:)
      messages_for_partition = @buffer.dig(topic, partition)
      return [] if messages_for_partition.nil? || messages_for_partition.empty?

      copy_of_messages(messages_for_partition)
    end

    # Clears messages across all topics and partitions.
    #
    # @return [nil]
    def clear
      @buffer = {}
      @size = 0
      @bytesize = 0
    end

    private

    def buffer_for(topic, partition)
      @buffer[topic] ||= {}
      @buffer[topic][partition] ||= []
    end

    def initialize_copy(source)
      super

      @buffer = copy_of(source.instance_variable_get(:@buffer))
    end

    def copy_of(buffer)
      buffer.each_with_object({}) do |(topic, messages_for_topic), copy|
        copy[topic] = messages_for_topic.each_with_object({}) do |(partition, messages_for_partition), partitions_copy|
          next if messages_for_partition.empty?

          partitions_copy[partition] = copy_of_messages(messages_for_partition)
        end
      end
    end

    def copy_of_messages(messages)
      messages.map { |message| copy_of_message(message) }
    end

    # Duplicates a buffered record so that readers can't mutate the message
    # that is waiting to be sent. `dup` copies the scalar attributes; the
    # key, value and headers are copied explicitly because they're mutable.
    def copy_of_message(message)
      copy = message.dup

      copy_mutable_value(copy, :@key)
      copy_mutable_value(copy, :@value)
      copy_headers(copy)

      copy
    end

    def copy_mutable_value(copy, ivar)
      return unless copy.instance_variable_defined?(ivar)

      value = copy.instance_variable_get(ivar)
      copy.instance_variable_set(ivar, duplicate_value(value))
    end

    def copy_headers(copy)
      return unless copy.instance_variable_defined?(:@headers)

      headers = copy.instance_variable_get(:@headers)
      copy.instance_variable_set(:@headers, duplicate_headers(headers))
    end

    def duplicate_headers(headers)
      case headers
      when Hash
        headers.each_with_object({}) do |(key, value), copy|
          copy[duplicate_value(key)] = duplicate_value(value)
        end
      when Array
        headers.map { |entry| duplicate_header_entry(entry) }
      else
        duplicate_value(headers)
      end
    end

    def duplicate_header_entry(entry)
      entry.is_a?(Array) ? entry.map { |value| duplicate_value(value) } : duplicate_value(entry)
    end

    def duplicate_value(value)
      case value
      when String
        value.dup
      when Array
        value.map { |entry| duplicate_value(entry) }
      when Hash
        value.each_with_object({}) do |(key, entry), copy|
          copy[duplicate_value(key)] = duplicate_value(entry)
        end
      else
        value
      end
    end
  end
end
