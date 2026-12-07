# frozen_string_literal: true

require "monitor"

class Redis
  class Distributed
    # Base error for the explicit two-phase fieldset rotation protocol (see
    # Redis::Distributed#prepare_himport_rotation). A failed rotation never changes the
    # fieldset himport_set calls write through until it is published successfully.
    class HimportRotationError < StandardError; end

    # Raised when a rotation cannot be published (or finished) because not every ring node
    # has acknowledged the new generation on its current connection.
    class HimportRotationNotReady < HimportRotationError; end

    # A pinned view of one logical fieldset at a fixed generation. Instances are created by
    # Redis::Distributed#himport_batch; every set they issue targets the generation that was
    # current when the batch started, so a rotation published while the batch is running can
    # never reorder the positional values the batch sends.
    class HimportBatch
      # @api private
      def initialize(distributed, fieldset_name, generation)
        @distributed = distributed
        @fieldset_name = fieldset_name.to_s
        @generation = generation
      end

      # The generation this batch pins. Survives a later publish of another generation.
      #
      # @return [Integer]
      attr_reader :generation

      # Write through the pinned generation. Raises HimportRotationError if the generation
      # has been discarded (e.g. the rotation was aborted or its predecessor cleaned up).
      #
      # @param [String] key hash key to create or overwrite
      # @param [Array<String>] values ordered values paired with the pinned field list
      # @return [String] `"OK"`
      def himport_set(key, values)
        @distributed.send(:himport_set_generation, key, @fieldset_name, @generation, values)
      end
    end

    # @api private
    #
    # Coordinates the prepare/publish lifecycle of one logical fieldset name across the ring.
    # Each schema version is prepared under a distinct generated fieldset name on every node;
    # the active generation is only switched once every node has acknowledged it on its
    # *current* connection. A node whose physical connection was replaced after acknowledging
    # loses that acknowledgement (fieldsets are per-connection session state) and must be
    # prepared again before the rotation can publish.
    class HimportCoordinator
      include MonitorMixin

      # Prefix of the concrete per-generation fieldset names sent to the servers. The suffix
      # makes every generation a distinct server-side fieldset, so publishing never overwrites
      # the definition a previously started batch is still writing through.
      NAME_PREFIX = "__redis_rb_rotation__"
      private_constant :NAME_PREFIX

      # @param fieldset_name [String] logical fieldset name callers use with himport_set
      # @param ring [Redis::Distributed] used to reach the nodes and read their connection keys
      def initialize(fieldset_name, ring)
        super()
        @fieldset_name = fieldset_name.to_s
        @ring = ring
        @generation = 0
        @active_generation = nil
        # Predecessor generation waiting for finish! to discard it after a publish. Cleared by
        # finish! (or by any teardown), so a second finish is an explicit error rather than a
        # silent no-op that could mask a lifecycle bug in the caller.
        @last_finished_generation = nil
        # Set once finish! has run; reset by the next publish, which produces a new predecessor.
        @finish_consumed = false
        # Generation number => frozen field list, retained for every generation still alive
        # (the active one plus a pending predecessor), so a set can always resolve its layout.
        @generation_fields = {}
        # The pending rotation: { generation:, fields:, acks: { node => connection_key } }.
        @pending = nil
      end

      # The generation himport_set currently writes through, or nil before the first publish.
      attr_reader :active_generation

      # Whether a publish left a predecessor generation waiting for finish! to clean it up.
      def needs_finish?
        synchronize { !@last_finished_generation.nil? }
      end

      # Whether finish! has already consumed the predecessor the latest publish produced.
      def finish_consumed?
        synchronize { @finish_consumed }
      end

      # Whether at least one generation has ever been published.
      def published?
        synchronize { !@active_generation.nil? }
      end

      # The concrete server-side fieldset name for a generation of this logical fieldset.
      def self.generated_name(fieldset_name, generation)
        "#{NAME_PREFIX}#{fieldset_name}:#{generation}"
      end

      def generated_name(generation)
        self.class.generated_name(@fieldset_name, generation)
      end

      # Prepare a new generation on every node that has not already acknowledged it on its
      # current connection. Nodes already holding a valid acknowledgement are not contacted
      # again, so a retry never redoes confirmed work. Returns true once every node is ready.
      def prepare!(nodes, fields)
        synchronize do
          start_or_reuse_pending(fields)
          prepare_missing_locked(nodes)
          ready_locked?(nodes)
        end
      end

      # Whether every node has acknowledged the pending generation on its current connection.
      def ready?(nodes)
        synchronize { ready_locked?(nodes) }
      end

      # Atomically make the pending generation the active one. The previously active
      # generation is kept on every node until finish! discards it, so batches already
      # writing through it keep using the original field order.
      def publish!(nodes)
        synchronize do
          unless ready_locked?(nodes)
            raise HimportRotationNotReady,
                  "fieldset #{@fieldset_name.inspect} is not prepared on every current connection"
          end

          previous = @active_generation
          @active_generation = @pending.fetch(:generation)
          @pending = nil
          @last_finished_generation = previous
          @finish_consumed = false
          previous
        end
      end

      # Discard the predecessor of the now-active generation once the caller has no batch left
      # using it. Only valid right after a successful publish; returns the cleaned-up
      # generation, or nil when there was no predecessor.
      def finish!(nodes)
        synchronize do
          stale = @last_finished_generation
          raise HimportRotationError, "nothing to finish for #{@fieldset_name.inspect}" unless stale

          nodes.each { |node| node.himport_discard(generated_name(stale)) }
          @generation_fields.delete(stale)
          @last_finished_generation = nil
          @finish_consumed = true
          stale
        end
      end

      # Abort a prepared-but-unpublished rotation, discarding its generated fieldset from every
      # node that acknowledged it. The active generation is untouched.
      def discard_pending!(nodes)
        synchronize do
          return nil unless @pending

          stale = @pending.fetch(:generation)
          @pending.fetch(:acks).each_key { |node| node.himport_discard(generated_name(stale)) }
          @generation_fields.delete(stale)
          @pending = nil
          stale
        end
      end

      # Discard every generation of this fieldset on one node (used by himport_discard). State
      # is intentionally left in place until #reset! so every ring node receives the same set
      # of DISCARD commands even though they are visited sequentially.
      def discard_generations_on!(node)
        synchronize do
          @generation_fields.keys.each { |generation| node.himport_discard(generated_name(generation)) }
        end
      end

      # Drop all rotation state without issuing any command, used when a DISCARDALL on the node
      # already removed every server-side fieldset in one round trip.
      def reset!
        synchronize { reset_locked }
      end

      # Replay the active generation onto a node joining the ring. Pending generations are not
      # replayed: the join itself counts as a not-yet-prepared node that blocks publish.
      def replay_active!(node)
        synchronize do
          return unless @active_generation

          node.himport_prepare(generated_name(@active_generation), @generation_fields.fetch(@active_generation))
        end
      end

      # Concrete fieldset name a set must use for the given generation, verifying the
      # generation still exists. Raises if it was discarded.
      def name_for_generation(generation)
        synchronize do
          unless @generation_fields.key?(generation)
            raise HimportRotationError,
                  "generation #{generation} of #{@fieldset_name.inspect} is no longer available"
          end

          generated_name(generation)
        end
      end

      private

      def reset_locked
        @generation_fields.clear
        @active_generation = nil
        @last_finished_generation = nil
        @finish_consumed = true
        @pending = nil
      end

      def start_pending(fields)
        @generation += 1
        generation = @generation
        @generation_fields[generation] = fields.dup.freeze
        @pending = { generation: generation, fields: fields.dup.freeze, acks: {} }
      end

      # A second call with the same layout is the documented retry path for a partial failure:
      # keep the pending generation (and its acknowledgements) and only fill in nodes still
      # missing a current-connection acknowledgement. A genuinely different layout starts a new
      # generation so a caller never silently mutates a generation some node already confirmed.
      def start_or_reuse_pending(fields)
        return start_pending(fields) unless @pending

        unless @pending.fetch(:fields) == fields
          raise HimportRotationError,
                "a rotation of #{@fieldset_name.inspect} is already prepared with a different " \
                "layout; publish or discard it before changing the fields"
        end
      end

      def prepare_missing_locked(nodes)
        # Track each node this call actually sends a PREPARE to. When one node rejects, only
        # that node's acknowledgement is dropped: a sibling node that confirmed in the same
        # fan-out (or in an earlier call) keeps its ack, so retrying never redoes confirmed work.
        attempted = []
        begin
          nodes.reject do |node|
            current = @ring.send(:himport_connection_key, node)
            if @pending.fetch(:acks)[node] == current
              true
            else
              attempted << node
              node.himport_prepare(generated_name(@pending.fetch(:generation)), @pending.fetch(:fields))
              @pending.fetch(:acks)[node] = current
              true
            end
          end
        rescue StandardError
          # The failing node's PREPARE never produced a server-side fieldset; any ack recorded
          # for it before the exception is invalid and must not block a correct retry.
          @pending.fetch(:acks).delete(attempted.last)
          raise
        end
      end

      def ready_locked?(nodes)
        return false unless @pending

        acks = @pending.fetch(:acks)
        nodes.all? { |node| acks[node] == @ring.send(:himport_connection_key, node) }
      end
    end
  end
end
