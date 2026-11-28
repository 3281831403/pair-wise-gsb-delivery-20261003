# frozen_string_literal: true

module Shoryuken
  module Polling
    # Tracks which processing group currently owns each polled queue, and the assignment generation it was last
    # (re)assigned under.
    #
    # Operators can move a queue between processing groups while the process is running. A long poll that was already
    # issued keeps the {QueueBinding} it was issued with; this registry is the authority that tells a late response
    # whether that attribution is still recognized. The registry never cancels an in-flight fetch and never touches a
    # queue other than the ones being changed, so unrelated queues keep polling exactly as before.
    #
    # Every (re)assignment bumps a monotonically increasing generation. A binding is {QueueBinding#current?} only while
    # its group is still the queue's group and its generation is still the latest one. A superseded binding stays
    # {QueueBinding#bound?} while a group still polls the queue, and becomes {QueueBinding#orphaned?} once the queue is
    # unbound from every group: then its late response must be returned to SQS rather than dispatched.
    #
    # The registry is thread-safe: runtime reconfiguration runs concurrently with the dispatch threads that capture a
    # binding for every poll.
    #
    # @example Moving a queue to another group
    #   binding = registry.rebind('events', to: 'priority')
    #   binding.group       # => 'priority'
    #   binding.current?    # => true
    #
    # @example Recognizing a fetch issued before the move
    #   stale = registry.binding_for('events')
    #   registry.rebind('events', to: 'priority')
    #   stale.current?      # => false (the group changed)
    #   stale.bound?        # => true  (a group still polls it)
    #
    # @see QueueBinding
    # @see Shoryuken::Options#rebind_queue
    class BindingRegistry
      # The stored assignment of one queue: the group that polls it and the generation it was assigned under
      Assignment = Struct.new(:group, :generation)

      # Creates an empty registry
      def initialize
        @mutex = Mutex.new
        @assignments = {}
        @counter = 0
        @subscribers = []
      end

      # Assigns a queue to a processing group, as boot configuration does. Re-assigning the queue to the group it
      # already belongs to is a no-op and keeps the generation, so re-running the boot configuration never invalidates
      # fetches that were already issued.
      #
      # @param queue [String, Symbol] the queue name
      # @param group [String, Symbol, nil] the group that polls the queue
      # @return [QueueBinding] the resulting attribution
      def assign(queue, group)
        queue = queue.to_s
        group = group.nil? ? nil : group.to_s

        binding, previous, changed = @mutex.synchronize do
          existing = @assignments[queue]

          if existing && existing.group == group
            [build(queue, existing), nil, false]
          else
            @counter += 1
            @assignments[queue] = Assignment.new(group, @counter)
            [build(queue, @assignments[queue]), existing && build(queue, existing), true]
          end
        end

        notify(binding, previous) if changed
        binding
      end

      # Rebinds a queue to a processing group while the process is running, always bumping the generation so that a
      # fetch issued before the call keeps its old attribution instead of being silently re-labelled.
      #
      # @param queue [String, Symbol] the queue name
      # @param to [String, Symbol, nil] the group that must now poll the queue, or nil to unbind it
      # @return [QueueBinding] the resulting attribution
      def rebind(queue, to:)
        queue = queue.to_s
        to = to.nil? ? nil : to.to_s

        binding, previous = @mutex.synchronize do
          existing = @assignments[queue]
          @counter += 1

          if to.nil?
            @assignments.delete(queue)
          else
            @assignments[queue] = Assignment.new(to, @counter)
          end

          new_binding = QueueBinding.new(queue, to, @counter, registry: self)
          [new_binding, existing && build(queue, existing)]
        end

        notify(binding, previous)
        binding
      end

      # Removes a queue from every group. Its existing bindings become orphaned, so their late responses are returned
      # instead of being dispatched under a new identity.
      #
      # @param queue [String, Symbol] the queue name
      # @return [QueueBinding, nil] the attribution that was removed, or nil when the queue was not assigned
      def unbind(queue)
        queue = queue.to_s

        previous = @mutex.synchronize do
          existing = @assignments.delete(queue)
          existing && build(queue, existing)
        end

        notify(nil, previous) if previous
        previous
      end

      # Returns the current attribution of a queue, or nil when the queue is not polled by any group
      #
      # @param queue [String, Symbol] the queue name
      # @return [QueueBinding, nil] the live attribution
      def binding_for(queue)
        queue = queue.to_s

        @mutex.synchronize do
          existing = @assignments[queue]
          existing && !existing.group.nil? ? build(queue, existing) : nil
        end
      end

      # Checks whether a binding still describes the live assignment of its queue: the queue is still polled by the same
      # group under the same generation. Its response may be processed as usual.
      #
      # @param binding [QueueBinding, nil] the attribution captured when a fetch was issued
      # @return [Boolean] true when the assignment did not change since the fetch was issued
      def current?(binding)
        return false if binding.nil?

        @mutex.synchronize do
          existing = @assignments[binding.queue_name]
          !existing.nil? && existing.group == binding.group && existing.generation == binding.generation
        end
      end

      # Checks whether a queue is still polled by any group. A late response for a bound queue is still recognized; one
      # for an unbound queue is not.
      #
      # @param queue [String, Symbol] the queue name
      # @return [Boolean] true while some group polls the queue
      def bound?(queue)
        @mutex.synchronize do
          existing = @assignments[queue.to_s]
          !existing.nil? && !existing.group.nil?
        end
      end

      # Returns the group that currently polls a queue
      #
      # @param queue [String, Symbol] the queue name
      # @return [String, nil] the group name, or nil when the queue is not assigned
      def group_for(queue)
        @mutex.synchronize { @assignments[queue.to_s]&.group }
      end

      # Returns a snapshot of every live assignment, keyed by queue name
      #
      # @return [Hash{String => QueueBinding}] the attributions
      def assignments
        @mutex.synchronize do
          @assignments.each_with_object({}) { |(queue, assignment), snapshot| snapshot[queue] = build(queue, assignment) }
        end
      end

      # Reconciles the registry with a boot configuration: queues listed by a group are assigned to it, and queues no
      # longer listed by any group are forgotten. A queue that already has the same group keeps its generation.
      #
      # @param groups [Hash] the `Shoryuken.groups` configuration
      # @return [void]
      def synchronize(groups)
        desired = {}
        groups.each do |group, options|
          Array(options[:queues]).each { |queue| desired[queue.to_s] ||= group.to_s }
        end

        changes = @mutex.synchronize do
          changed = []

          desired.each do |queue, group|
            existing = @assignments[queue]
            next if existing && existing.group == group

            @counter += 1
            @assignments[queue] = Assignment.new(group, @counter)
            changed << [build(queue, @assignments[queue]), existing && build(queue, existing)]
          end

          (@assignments.keys - desired.keys).each do |queue|
            existing = @assignments.delete(queue)
            changed << [nil, build(queue, existing)]
          end

          changed
        end

        changes.each { |binding, previous| notify(binding, previous) }
      end

      # Registers a callback invoked after every assignment change, with the new attribution and the previous one
      # (either may be nil).
      #
      # @yieldparam binding [QueueBinding, nil] the new attribution
      # @yieldparam previous [QueueBinding, nil] the attribution it replaced
      # @return [Proc] the subscriber, to pass to {#unsubscribe}
      def subscribe(&block)
        @mutex.synchronize { @subscribers << block }
        block
      end

      # Removes a callback registered with {#subscribe}
      #
      # @param subscriber [Proc] the subscriber returned by {#subscribe}
      # @return [void]
      def unsubscribe(subscriber)
        @mutex.synchronize { @subscribers.delete(subscriber) }
      end

      # Removes every assignment, generation and subscriber
      #
      # @return [void]
      def clear
        @mutex.synchronize do
          @assignments.clear
          @subscribers.clear
        end
      end

      private

      # Builds a frozen binding tied to this registry
      #
      # @param queue [String] the queue name
      # @param assignment [Assignment] the stored assignment
      # @return [QueueBinding] the binding
      def build(queue, assignment)
        QueueBinding.new(queue, assignment.group, assignment.generation, registry: self)
      end

      # Invokes the subscribers for one change outside the registry mutex, so a subscriber can read the registry
      # without deadlocking and a raising subscriber cannot break the assignment.
      #
      # @param binding [QueueBinding, nil] the new attribution
      # @param previous [QueueBinding, nil] the previous attribution
      # @return [void]
      def notify(binding, previous)
        subscribers = @mutex.synchronize { @subscribers.dup }
        return if subscribers.empty?

        subscribers.each do |subscriber|
          subscriber.call(binding, previous)
        rescue => e
          Shoryuken.logger.error { "Polling binding subscriber failed: #{e.class}: #{e.message}" }
        end
      end
    end
  end
end
