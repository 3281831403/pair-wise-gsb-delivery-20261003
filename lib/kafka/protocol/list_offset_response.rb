# frozen_string_literal: true

module Kafka
  module Protocol

    # A response to a list offset request.
    #
    # ## API Specification
    #
    #     OffsetResponse => [TopicName [PartitionOffsets]]
    #       ThrottleTimeMS => int32
    #       PartitionOffsets => Partition ErrorCode Timestamp Offset
    #       Partition => int32
    #       ErrorCode => int16
    #       Timestamp => int64
    #       Offset => int64
    #
    class ListOffsetResponse
      class TopicOffsetInfo
        attr_reader :name, :partition_offsets

        def initialize(name:, partition_offsets:)
          @name = name
          @partition_offsets = partition_offsets
        end
      end

      class PartitionOffsetInfo
        attr_reader :partition, :error_code, :timestamp, :offset

        def initialize(partition:, error_code:, timestamp:, offset:)
          @partition = partition
          @error_code = error_code
          @timestamp = timestamp
          @offset = offset
        end
      end

      attr_reader :topics

      def initialize(topics:)
        @topics = topics
      end

      def offset_for(topic, partition)
        topic_info = topic_info_for(topic)

        if topic_info.nil?
          raise UnknownTopicOrPartition, "Unknown topic #{topic}"
        end

        partition_info = partition_info_for(topic_info, partition)

        if partition_info.nil?
          raise UnknownTopicOrPartition, "Unknown partition #{topic}/#{partition}"
        end

        Protocol.handle_error(partition_info.error_code)

        partition_info.offset
      end

      # Looks up the offset information for a partition without raising when
      # the broker left that partition out of an otherwise valid topic entry.
      #
      # A missing entry and a genuine offset of `0` are deliberately distinct:
      # a real offset of zero is returned as a `PartitionOffsetInfo` whose
      # `offset` is `0`, while a missing entry yields `nil`. Callers that need
      # to carry the request forward must therefore test explicitly for `nil`
      # instead of relying on the truthiness of the offset.
      #
      # A topic that is absent from the response is still treated as an error,
      # since none of its partitions can be answered and silently retrying would
      # hide an unknown or unavailable topic. Error codes reported for a
      # partition that *is* present are raised as usual.
      #
      # @param topic [String]
      # @param partition [Integer]
      # @return [PartitionOffsetInfo, nil]
      def offset_info_for(topic, partition)
        topic_info = topic_info_for(topic)

        if topic_info.nil?
          raise UnknownTopicOrPartition, "Unknown topic #{topic}"
        end

        partition_info = partition_info_for(topic_info, partition)
        return nil if partition_info.nil?

        Protocol.handle_error(partition_info.error_code)

        partition_info
      end

      def self.decode(decoder)
        _throttle_time_ms = decoder.int32
        topics = decoder.array do
          name = decoder.string

          partition_offsets = decoder.array do
            PartitionOffsetInfo.new(
              partition: decoder.int32,
              error_code: decoder.int16,
              timestamp: decoder.int64,
              offset: decoder.int64
            )
          end

          TopicOffsetInfo.new(
            name: name,
            partition_offsets: partition_offsets
          )
        end

        new(topics: topics)
      end

      private

      def topic_info_for(topic)
        @topics.find {|t| t.name == topic }
      end

      def partition_info_for(topic_info, partition)
        topic_info.partition_offsets.find {|p| p.partition == partition }
      end
    end
  end
end
