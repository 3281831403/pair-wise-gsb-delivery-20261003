module Benchmark
  module IPS
    class Job
      # A Window is one settled measurement interval.
      #
      # A window may contain several timed batches (loop repetitions), but it
      # represents a single precision observation: #rate is computed from the
      # total iterations and the total measured time of the whole window, never
      # from the individual batches inside it.
      class Window
        # @return [Integer] 1-based position of the window attempt.
        attr_reader :index

        # @return [Integer] cycles run per timed batch.
        attr_reader :cycles

        # @return [Array<Float>] microseconds recorded for each timed batch.
        attr_reader :measurements_us

        # @return [Integer] total iterations run in the window.
        attr_reader :iterations

        # @return [Float] total measured microseconds in the window.
        attr_reader :measured_us

        # @param index [Integer] 1-based position of the window attempt.
        # @param cycles [Integer] cycles run per timed batch.
        # @param measurements_us [Array<Float>] per-batch measured microseconds.
        # @param iterations [Integer] total iterations run in the window.
        def initialize(index, cycles, measurements_us, iterations)
          @index = index
          @cycles = cycles
          @measurements_us = measurements_us
          @iterations = iterations
          @measured_us = measurements_us.inject(0, :+)
        end

        # Per-batch iterations-per-second samples, used for the standard
        # deviation statistics of the aggregated report.
        # @return [Array<Float>] iterations per second of each batch.
        def samples
          @samples ||= @measurements_us.map { |time_us|
            Timing::MICROSECONDS_PER_SECOND * (@cycles.to_f / time_us)
          }
        end

        # The single precision observation represented by this window.
        # @return [Float] iterations per second across the whole window.
        def rate
          return 0.0 if @measured_us <= 0

          Timing::MICROSECONDS_PER_SECOND * (@iterations.to_f / @measured_us)
        end

        # A window only counts as a valid precision observation when the clock
        # actually advanced and at least one batch was measured.
        # @return [Boolean] true if the window produced a usable observation.
        def progressed?
          @measured_us > 0 && !@measurements_us.empty?
        end

        # Serialize the settled window for interim (hold/save) reports.
        # @return [Hash] JSON-friendly representation.
        def to_h
          {
            "index" => @index,
            "cycles" => @cycles,
            "measurements_us" => @measurements_us,
            "iterations" => @iterations,
            "measured_us" => @measured_us,
          }
        end

        # Rebuild a settled window from an interim report.
        # @param hash [Hash] representation produced by #to_h.
        # @return [Window]
        def self.from_h(hash)
          new(hash["index"], hash["cycles"], hash["measurements_us"], hash["iterations"])
        end
      end
    end
  end
end
