# frozen_string_literal: true

module Kafka
  class FetchedOffsetResolver
    def initialize(logger:)
      @logger = TaggedLogger.new(logger)
    end

    def resolve!(broker, topics)
      pending_topics = filter_pending_topics(topics)
      return topics if pending_topics.empty?

      response = broker.list_offsets(topics: pending_topics)
      unresolved = []

      pending_topics.each do |topic, partitions|
        partitions.each do |options|
          partition = options.fetch(:partition)
          offset_info = response.offset_info_for(topic, partition)

          # The broker is not guaranteed to answer for every partition in a
          # single round. A missing entry is not the same as an offset of `0`,
          # so the partition keeps its negative `fetch_offset` sentinel and
          # will be asked for again on the next round. Partition errors are
          # raised by #offset_info_for, exactly like #offset_for would.
          if offset_info.nil?
            @logger.debug "No offset returned for #{topic}/#{partition}, keeping it pending"
            unresolved << "#{topic}/#{partition}"
            next
          end

          resolved_offset = offset_info.offset

          @logger.debug "Offset for #{topic}/#{partition} is #{resolved_offset.inspect}"

          topics[topic][partition][:fetch_offset] = resolved_offset
        end
      end

      # A single warning per round makes the incomplete resolution observable
      # without a line per partition. Fetch rounds are paced by the fetch long
      # poll, so this does not turn into a log flood.
      if unresolved.any?
        @logger.warn "list_offsets did not return an offset for #{unresolved.join(', ')}; will ask again on the next round"
      end

      topics
    end

    private

    def filter_pending_topics(topics)
      pending_topics = {}
      topics.each do |topic, partitions|
        partitions.each do |partition, options|
          offset = options.fetch(:fetch_offset)
          next if offset >= 0

          @logger.debug "Resolving offset `#{offset}` for #{topic}/#{partition}..."

          pending_topics[topic] ||= []
          pending_topics[topic] << {
            partition: partition,
            time: offset
          }
        end
      end
      pending_topics
    end
  end
end
