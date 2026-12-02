# frozen_string_literal: true

module Semian
  module Simple
    # Counts successes and failures over a trailing window, in buckets of `precision` seconds.
    # Only active buckets are kept, so a fine precision does not allocate a slot for every possible tick.
    # Totals are kept next to the buckets, and both are updated by the same window advance.
    class TimeBucketedCounter # :nodoc:
      DEFAULT_PRECISION = 1
      PRECISION_KEYS = [:time_precision, :resolution, :granularity, :bucket_width].freeze

      # A hash-like view of one side of the buckets, kept for compatibility with callers that inspect the counters.
      class SparseCounts
        include Enumerable

        def initialize(buckets, index)
          @buckets = buckets
          @index = index
        end

        def each
          return enum_for unless block_given?

          @buckets.each { |_tick, counts| yield counts[@index] }
        end

        def [](tick)
          counts = @buckets[tick]
          counts ? counts[@index] : 0
        end

        def keys
          @buckets.keys
        end

        def values
          @buckets.values.map { |counts| counts[@index] }
        end

        def sum
          values.sum
        end

        def size
          @buckets.size
        end

        def empty?
          @buckets.empty?
        end
      end

      attr_reader :window, :precision

      def initialize(window:, precision: DEFAULT_PRECISION, **options)
        precision = option_or_default(options, precision)
        unless precision.is_a?(Numeric) && precision.real? && precision.finite? && precision > 0
          raise ArgumentError, "precision must be a positive number, got #{precision}"
        end

        @window = window
        @precision = precision
        @precision_rational = rational(precision)
        @window_ticks = (rational(window) / @precision_rational).ceil
        clear
      end

      def record_success
        advance
        bucket[0] += 1
        @total_successes += 1
      end

      def record_failure
        advance
        bucket[1] += 1
        @total_failures += 1
      end

      def counts
        advance
        [@total_successes, @total_failures]
      end

      # Clears after running the block; a thread-safe counter records nothing in between.
      def clear
        yield if block_given?
        @buckets = {}
        @successes = SparseCounts.new(@buckets, 0)
        @failures = SparseCounts.new(@buckets, 1)
        @total_successes = @total_failures = 0
        @tick = tick_for(current_second)
        self
      end

      def synchronize
        yield
      end

      def destroy
        clear
      end

      private

      def option_or_default(options, default)
        key = PRECISION_KEYS.find { |candidate| options.key?(candidate) }
        key ? options[key] : default
      end

      # Only active buckets are visited. The buckets are appended in increasing tick order, so the first expired one
      # marks the end of the expired range; an idle period does not make us scan slots that were never used.
      def advance
        tick = tick_for(current_second)
        # A clock that goes backwards keeps recording into the newest bucket.
        return @tick if tick <= @tick

        @tick = tick
        cutoff = @tick - @window_ticks
        while (entry = @buckets.first) && entry[0] <= cutoff
          expired_tick, expired = entry
          @buckets.delete(expired_tick)
          @total_successes -= expired[0]
          @total_failures -= expired[1]
        end
        @tick
      end

      def bucket
        @buckets[@tick] ||= [0, 0]
      end

      # A tick covers [tick * precision, (tick + 1) * precision). A bucket exactly one window old has expired.
      def tick_for(timestamp)
        (rational(timestamp) / @precision_rational).floor
      end

      def rational(value)
        value.is_a?(Float) ? Rational(value.to_s) : value.to_r
      end

      def current_second
        Process.clock_gettime(Process::CLOCK_MONOTONIC)
      end
    end
  end

  module ThreadSafe
    class TimeBucketedCounter < Simple::TimeBucketedCounter
      def initialize(**)
        @lock = Mutex.new
        super
      end

      def record_success
        @lock.synchronize { super }
      end

      def record_failure
        @lock.synchronize { super }
      end

      def counts
        @lock.synchronize { super }
      end

      def clear(&block)
        @lock.synchronize { super }
      end

      def synchronize(&block)
        @lock.synchronize(&block)
      end
    end
  end
end
