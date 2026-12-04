require 'json'

module Resque
  # QueueSelector decides the order in which a Worker probes its queues on
  # each polling round.
  #
  # Two strategies are shipped:
  #
  # * +:strict+ - the historical behavior. Queues are probed in the exact
  #   order produced by the worker's queue list (named queues first, glob
  #   expansions after) and the first queue holding a job wins. This is the
  #   default and keeps strict high-to-low priority semantics.
  # * +:weighted_round_robin+ (also called +:fair+) - queues share polling
  #   opportunities according to configured weights. A queue that is probed
  #   but is empty does not consume any quota; only a real claim advances the
  #   queue's cursor. State is keyed by queue name, so queues joining or
  #   leaving a glob do not reset or shift the other queues' cursors.
  module QueueSelector
    # Names accepted by {QueueSelector.build}.
    STRATEGY_ALIASES = {
      'strict' => :strict,
      'priority' => :strict,
      'fair' => :weighted_round_robin,
      'weighted_round_robin' => :weighted_round_robin,
      'wrr' => :weighted_round_robin
    }.freeze

    # Builds a selector from a strategy name (String or Symbol) and a weight
    # map. Unknown strategies raise ArgumentError so that a typo in
    # configuration fails loudly instead of silently falling back.
    def self.build(strategy = :strict, weights = {})
      name = STRATEGY_ALIASES[strategy.to_s]
      raise ArgumentError, "unknown queue selector strategy #{strategy.inspect}" unless name

      case name
      when :strict
        StrictPriority.new
      when :weighted_round_robin
        WeightedRoundRobin.new(weights)
      end
    end

    # Parses the JSON weight map accepted through ENV, e.g.
    # +RESQUE_QUEUE_WEIGHTS='{"fast":2,"slow":1}'+. An empty/blank value
    # means "every queue keeps its default weight of 1".
    def self.load_weights(raw)
      return {} if raw.nil? || raw.to_s.strip.empty?

      parsed = JSON.parse(raw.to_s)
      raise ArgumentError, 'queue weights must be a JSON object' unless parsed.is_a?(Hash)

      parsed.each_with_object({}) do |(queue, weight), normalized|
        normalized[queue.to_s] = weight
      end
    end

    # Historical scheduling: probe candidates in order, return the first
    # truthy result from the reservation block.
    class StrictPriority
      def strategy
        :strict
      end

      def weights
        {}
      end

      # Kept for interface parity. Strict mode holds no per-queue state.
      def claims
        {}
      end

      def select(candidates)
        candidates.each do |queue|
          job = yield(queue)
          return job if job
        end

        nil
      end

      def reconcile(_candidates)
        self
      end
    end

    # Fair scheduling driven by a normalized claim counter.
    #
    # On every round the eligible queue whose +claims / weight+ ratio is
    # smallest is probed first. If it is empty, the next eligible queue is
    # considered without touching any counter, so "just looking" never burns
    # quota and an all-empty round returns nil. Only a block result that is
    # truthy - a genuine claim - increments the queue's counter.
    class WeightedRoundRobin
      attr_reader :weights, :claims

      def initialize(weights = {})
        self.weights = weights
        @claims = Hash.new(0)
      end

      def strategy
        :weighted_round_robin
      end

      def weights=(new_weights)
        normalized = {}
        (new_weights || {}).each do |queue, weight|
          unless weight.is_a?(Numeric) && weight.to_f.positive?
            raise ArgumentError,
                  "queue weight for #{queue.inspect} must be a positive number, got #{weight.inspect}"
          end

          normalized[queue.to_s] = weight
        end
        @weights = normalized
      end

      # Returns the effective weight of a queue. An exact entry in the weight
      # map wins; otherwise the first glob pattern (insertion order) that
      # matches wins; otherwise the default weight of 1 is used.
      def weight_for(queue)
        name = queue.to_s
        return weights[name] if weights.key?(name)

        glob = weights.find do |pattern, _|
          pattern.include?('*') && File.fnmatch?(pattern, name)
        end
        glob ? glob.last : 1
      end

      # Probes candidates in weighted order. Duplicate candidate entries
      # (several globs can expand to the same queue) are collapsed so a
      # single queue is only probed and counted once per round.
      def select(candidates)
        pending = candidates.uniq

        until pending.empty?
          queue = pending.min_by { |name| [Rational(claims[name], weight_for(name)), name] }
          job = yield(queue)

          if job
            claims[queue] += 1
            return job
          end

          pending.delete(queue)
        end

        nil
      end

      # Drops state for queues that are no longer members of the worker's
      # expanded queue list. Membership is recomputed every poll, so removed
      # queues (including glob matches that disappeared) expire naturally
      # instead of pinning memory or resurrecting with stale quota.
      def reconcile(candidates)
        live = candidates.uniq
        claims.each_key { |queue| claims.delete(queue) unless live.include?(queue) }
        self
      end

      # Explicit migration used when configuration is reloaded. Claim cursors
      # for queues still present in +candidates+ are carried over verbatim;
      # cursors for queues that left the configuration expire. Weight changes
      # take effect immediately against the preserved counters.
      def migrate(previous, candidates)
        live = candidates.uniq
        previous.claims.each do |queue, count|
          claims[queue] = count if live.include?(queue)
        end
        reconcile(live)
        self
      end
    end
  end
end
