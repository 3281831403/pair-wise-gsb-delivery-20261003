# frozen_string_literal: true

module Shoryuken
  module Polling
    # Immutable attribution of a single poll: the queue that was polled, the processing group it was polled for, and
    # the assignment generation under which that happened.
    #
    # A binding is created by {BindingRegistry#assign} (or {BindingRegistry#rebind}) and captured by the
    # {Shoryuken::Manager} immediately before it issues a fetch. It therefore keeps a stable identity even if the queue
    # is moved to another processing group - or unbound from every group - while the long poll is still open. The late
    # response can then be settled against the attribution it was issued with, instead of being re-labelled with
    # whatever group owns the queue by the time the response arrives.
    #
    # @example Settling a fetch against its attribution
    #   binding.current?   # => true while the same group still polls the queue under the same generation
    #   binding.bound?     # => true while some group still polls the queue
    #   binding.orphaned?  # => true once nothing polls the queue any more
    #
    # @see BindingRegistry
    # @see Shoryuken::Manager#settle
    class QueueBinding
      # @return [String] the queue this poll was issued for
      attr_reader :queue_name

      # @return [String, nil] the processing group the queue was assigned to when the poll was issued
      attr_reader :group

      # @return [Integer] the assignment generation of the queue when the poll was issued
      attr_reader :generation

      # Creates a frozen binding
      #
      # @param queue_name [String, Symbol] the queue name
      # @param group [String, Symbol, nil] the group that polled the queue
      # @param generation [Integer] the assignment generation of the queue
      # @param registry [BindingRegistry, nil] the registry that settles {#current?} and {#bound?}
      def initialize(queue_name, group, generation, registry: nil)
        @queue_name = queue_name.to_s
        @group = group.nil? ? nil : group.to_s
        @generation = generation
        @registry = registry

        freeze
      end

      # Checks whether this attribution is still the live assignment of its queue: the queue is still polled by the same
      # group under the same generation. The response of a still-current fetch is delivered and accounted as usual.
      #
      # @return [Boolean] true when the queue was not rebound or unbound since the fetch was issued
      def current?
        registry.current?(self)
      end

      # Checks whether the queue is still polled by some group, even if this attribution was superseded by a newer one.
      # A superseded but still-bound queue means the late response is recognized and may be delivered; a queue bound
      # only to nothing means it must be returned instead.
      #
      # @return [Boolean] true while the queue is still assigned to a processing group
      def bound?
        registry.bound?(queue_name)
      end

      # Checks whether the queue this poll was issued for is no longer polled by any group, so the late response must
      # be returned to SQS rather than dispatched.
      #
      # @return [Boolean] true when the attribution is no longer recognized
      def orphaned?
        !bound?
      end

      # Compares bindings by queue, group and generation (never by registry)
      #
      # @param other [Object] the object to compare with
      # @return [Boolean] true if both describe the same assignment
      def ==(other)
        other.is_a?(QueueBinding) &&
          queue_name == other.queue_name &&
          group == other.group &&
          generation == other.generation
      end

      alias_method :eql?, :==

      # @return [Integer] hash value over the attributed assignment
      def hash
        [self.class, queue_name, group, generation].hash
      end

      # @return [String] a readable representation of the attribution
      def to_s
        "queue=#{queue_name} group=#{group} generation=#{generation}"
      end

      alias_method :inspect, :to_s

      private

      # Returns the registry that settles this binding
      #
      # @return [BindingRegistry] the registry
      def registry
        @registry || Shoryuken.polling_bindings
      end
    end
  end
end
