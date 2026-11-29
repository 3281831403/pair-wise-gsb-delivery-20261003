# frozen_string_literal: true

require "kafka/protocol/member_assignment"

module Kafka
  class ConsumerGroup

    # A consumer group partition assignor
    class Assignor
      Partition = Struct.new(:topic, :partition_id)

      # @param cluster [Kafka::Cluster]
      # @param strategy [Object] an object that implements #protocol_type,
      #   #user_data, and #assign.
      def initialize(cluster:, strategy:)
        @cluster = cluster
        @strategy = strategy
      end

      def protocol_name
        @strategy.respond_to?(:protocol_name) ? @strategy.protocol_name : @strategy.class.to_s
      end

      def user_data
        @strategy.user_data if @strategy.respond_to?(:user_data)
      end

      # Assign the topic partitions to the group members.
      #
      # @param members [Hash<String, Kafka::Protocol::JoinGroupResponse::Metadata>] a hash
      #   mapping member ids to metadata.
      # @param topics [Array<String>] topics
      # @param previous_assignment [Hash, nil] the assignment produced by the
      #   previous generation, if known. It is passed through to strategies that
      #   accept it so they can keep assignments stable across rebalances.
      # @return [Hash<String, Kafka::Protocol::MemberAssignment>] a hash mapping member
      #   ids to assignments.
      def assign(members:, topics:, previous_assignment: nil)
        topic_partitions = topics.flat_map do |topic|
          begin
            partition_ids = @cluster.partitions_for(topic).map(&:partition_id)
          rescue UnknownTopicOrPartition
            raise UnknownTopicOrPartition, "unknown topic #{topic}"
          end
          partition_ids.map {|partition_id| Partition.new(topic, partition_id) }
        end

        group_assignment = {}

        members.each_key do |member_id|
          group_assignment[member_id] = Protocol::MemberAssignment.new
        end
        strategy_assignment = assign_with_strategy(members, topic_partitions, previous_assignment)
        strategy_assignment.each do |member_id, partitions|
          Array(partitions).each do |partition|
            group_assignment[member_id].assign(partition.topic, [partition.partition_id])
          end
        end

        group_assignment
      rescue Kafka::LeaderNotAvailable
        sleep 1
        retry
      end

      private

      def assign_with_strategy(members, partitions, previous_assignment)
        if strategy_accepts_previous_assignment?
          @strategy.call(
            cluster: @cluster,
            members: members,
            partitions: partitions,
            previous_assignment: previous_assignment,
          )
        else
          @strategy.call(cluster: @cluster, members: members, partitions: partitions)
        end
      end

      def strategy_accepts_previous_assignment?
        return @strategy_accepts_previous_assignment if defined?(@strategy_accepts_previous_assignment)

        @strategy_accepts_previous_assignment =
          @strategy.method(:call)
            .parameters
            .any? { |type, name| [:key, :keyrest].include?(type) && (type == :keyrest || name == :previous_assignment) }
      end
    end
  end
end
