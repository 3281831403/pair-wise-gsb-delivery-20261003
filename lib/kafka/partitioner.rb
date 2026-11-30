# frozen_string_literal: true

require "kafka/digest"

module Kafka

  # Assigns partitions to messages.
  class Partitioner
    # @param hash_function [Symbol, nil] the algorithm used to compute a messages
    #   destination partition. Default is :crc32
    # @param sticky [Boolean] whether to use sticky partitioning for keyless
    #   messages. When enabled, all keyless messages for a given topic are
    #   assigned to a single, randomly chosen partition until the producer
    #   confirms that the current batch has been delivered, at which point a
    #   new partition is selected. Each topic maintains its own selection.
    #   Messages with a partition key (or message key) are still assigned by
    #   hashing the key, and messages with an explicit partition are
    #   unaffected. Defaults to false, which preserves the original behavior
    #   of picking a random partition for every keyless message.
    def initialize(hash_function: nil, sticky: false)
      @digest = Digest.find_digest(hash_function || :crc32)
      @sticky = sticky

      # The currently selected sticky partition for each topic.
      @sticky_partitions = {}
    end

    # Assigns a partition number based on a partition key. If no explicit
    # partition key is provided, the message key will be used instead.
    #
    # If the key is nil, then a random partition is selected. Otherwise, a digest
    # of the key is used to deterministically find a partition. As long as the
    # number of partitions doesn't change, the same key will always be assigned
    # to the same partition.
    #
    # When sticky partitioning is enabled, keyless messages are assigned to the
    # topic's current sticky partition instead of a random one. The sticky
    # partition is re-selected if it is no longer valid for the topic's
    # current partition count, e.g. after a metadata update.
    #
    # @param partition_count [Integer] the number of partitions in the topic.
    # @param message [Kafka::PendingMessage] the message that should be assigned
    #   a partition.
    # @return [Integer] the partition number.
    def call(partition_count, message)
      raise ArgumentError if partition_count == 0

      # If no explicit partition key is specified we use the message key instead.
      key = message.partition_key || message.key

      if key.nil?
        @sticky ? sticky_partition_for(message.topic, partition_count) : rand(partition_count)
      else
        @digest.hash(key) % partition_count
      end
    end

    # Notifies the partitioner that all buffered messages for the given topics
    # have been delivered and acknowledged. The sticky partition selection for
    # these topics is cleared, so the next keyless message will select a new
    # partition. Topics that still have undelivered messages in the buffer
    # keep their current selection.
    #
    # @param topics [Array<String>] the topics whose batches were delivered.
    # @return [nil]
    def on_delivery(topics)
      topics.each {|topic| @sticky_partitions.delete(topic) }

      nil
    end

    private

    def sticky_partition_for(topic, partition_count)
      partition = @sticky_partitions[topic]

      # Re-select if there's no current selection or if the selected partition
      # is no longer available according to the latest metadata.
      if partition.nil? || partition >= partition_count
        partition = rand(partition_count)
        @sticky_partitions[topic] = partition
      end

      partition
    end
  end
end
