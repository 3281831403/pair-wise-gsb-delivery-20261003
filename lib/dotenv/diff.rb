module Dotenv
  # A diff between multiple states of ENV.
  class Diff
    # The initial state
    attr_reader :a

    # The final or current state
    attr_reader :b

    # Create a new diff. If given a block, the state of ENV after the block will be preserved as
    # the final state for comparison. Otherwise, the current ENV will be the final state.
    #
    # @param a [Hash] the initial state, defaults to a snapshot of current ENV
    # @param b [Hash] the final state, defaults to the current ENV
    # @yield [diff] a block to execute before recording the final state
    def initialize(a: snapshot, b: ENV, &block)
      @a, @b = a, b
      block&.call self
    ensure
      @b = snapshot if block
    end

    # Return a Hash of keys added with their new values
    def added
      b.slice(*(b.keys - a.keys))
    end

    # Returns a Hash of keys removed with their previous values
    def removed
      a.slice(*(a.keys - b.keys))
    end

    # Returns of Hash of keys changed with an array of their previous and new values
    def changed
      (b.slice(*a.keys).to_a - a.to_a).map do |(k, v)|
        [k, [a[k], v]]
      end.to_h
    end

    # Returns a Hash of all added, changed, and removed keys and their new values
    def env
      b.slice(*(added.keys + changed.keys)).merge(removed.transform_values { |v| nil })
    end

    # Returns true if any keys were added, removed, or changed
    def any?
      [added, removed, changed].any?(&:any?)
    end

    # Capture an immutable, repeatable record of this diff.
    #
    # The returned {Dotenv::Diff::Report} keeps two things side by side: a frozen deep copy of the
    # diff as it exists at this moment (via {#a}, {#b}, {#added}, {#removed}, {#changed}, {#env})
    # and the original, still-live state objects (via {#live_a}, {#live_b}). Later mutations of
    # those objects therefore cannot alter the sealed report, while they remain usable elsewhere.
    #
    # @param step [Object] an optional label identifying the step this comparison belongs to
    # @return [Dotenv::Diff::Report]
    def seal(step: nil)
      Report.new(self, step: step)
    end

    # A sealed snapshot of a {Dotenv::Diff} at a point in time.
    #
    # The diff data exposed by this object is deep frozen, so callers cannot rewrite the archived
    # before/after values (for example by mutating a string read out of the report). The original
    # state objects handed to the diff are retained unchanged and are still live.
    class Report
      # Raised when several reports cannot be joined because their intermediate states are not the
      # same object.
      class DisconnectedChain < ArgumentError; end

      # The label of the step this report belongs to, if one was given
      attr_reader :step

      # Join a sequence of reports, requiring each intermediate state to be the very same object.
      #
      # The final state of one report must be identical (the same object identity, not merely an
      # equal value) to the initial state of the next report. This guarantees the reports describe
      # one continuous chain of steps.
      #
      # @param reports [Array<Dotenv::Diff::Report>] the reports, in step order
      # @return [Array<Dotenv::Diff::Report>] the validated reports
      # @raise [Dotenv::Diff::Report::DisconnectedChain] if two adjacent reports do not share the
      #   same intermediate state
      def self.chain(*reports)
        flattened = reports.flatten
        flattened.each_cons(2).with_index(2) do |(previous, current), position|
          next if previous.live_b.equal?(current.live_a)

          raise DisconnectedChain, disconnect_message(previous, current, position)
        end
        flattened
      end

      # @param diff [Dotenv::Diff] the diff to seal
      # @param step [Object] an optional label for the step this comparison belongs to
      def initialize(diff, step: nil)
        @diff = diff
        @step = step
        @a = deep_freeze(deep_dup(diff.a))
        @b = deep_freeze(deep_dup(diff.b))
      end

      # The sealed initial state
      # @return [Hash]
      def a
        @a.dup
      end

      # The sealed final state
      # @return [Hash]
      def b
        @b.dup
      end

      # The original initial state object, still live and mutable by its owner
      # @return [Hash]
      def live_a
        @diff.a
      end

      # The original final state object, still live and mutable by its owner
      # @return [Hash]
      def live_b
        @diff.b
      end

      # Return a frozen Hash of keys added with their sealed new values
      def added
        @b.slice(*(@b.keys - @a.keys)).freeze
      end

      # Return a frozen Hash of keys removed with their sealed previous values
      def removed
        @a.slice(*(@a.keys - @b.keys)).freeze
      end

      # Return a frozen Hash of keys changed with an array of their sealed previous and new values
      def changed
        (@b.slice(*@a.keys).to_a - @a.to_a).map do |(key, value)|
          [key, [@a[key], value].freeze]
        end.to_h.freeze
      end

      # Return a frozen Hash of all sealed added, changed, and removed keys and their values
      def env
        @b.slice(*(added.keys + changed.keys))
          .merge(removed.transform_values { nil })
          .freeze
      end

      # Returns true if any keys were added, removed, or changed when the report was sealed
      def any?
        [added, removed, changed].any?(&:any?)
      end

      def self.label(report, position)
        report.step || "##{position}"
      end
      private_class_method :label

      def self.identity(object)
        "#{object.class} (object_id=#{object.object_id})"
      end
      private_class_method :identity

      def self.disconnect_message(previous, current, position)
        "Cannot join step #{label(previous, position - 1)} to step " \
          "#{label(current, position)}: the final state of the former " \
          "(#{identity(previous.live_b)}) is not the same object as the initial state of the " \
          "latter (#{identity(current.live_a)})."
      end
      private_class_method :disconnect_message

      private

      def deep_dup(value)
        case value
        when Hash
          value.each_with_object({}) { |(key, val), copy| copy[deep_dup(key)] = deep_dup(val) }
        when Array
          value.map { |element| deep_dup(element) }
        else
          value.dup
        end
      end

      def deep_freeze(value)
        case value
        when Hash
          value.each do |key, val|
            deep_freeze(key)
            deep_freeze(val)
          end
        when Array
          value.each { |element| deep_freeze(element) }
        end
        value.freeze
      end
    end

    private

    def snapshot
      # `dup` should not be required here, but some people use `stub_const` to replace ENV with
      # a `Hash`. This ensures that we get a frozen copy of that instead of freezing the original.
      # https://github.com/bkeepers/dotenv/issues/482
      ENV.to_h.dup.freeze
    end
  end
end
