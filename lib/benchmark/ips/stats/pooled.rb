module Benchmark
  module IPS
    module Stats

      # Stats used when measurements collected under different sampling
      # definitions are pooled together. Only the rate implied by the
      # total number of iterations and total measured time is meaningful,
      # so no error interval is pretended for the combined measurement.
      class Pooled
        include StatsMetric
        attr_reader :samples, :error

        def initialize(samples, measured_us, iterations)
          @samples = samples
          @error = nil
          @central_tendency =
            Timing::MICROSECONDS_PER_SECOND * (iterations.to_f / measured_us)
        end

        # Rate computed from the total iterations and total measured time.
        # @return [Float] central_tendency
        def central_tendency
          @central_tendency
        end

        # No relative slowdown error can be given without an interval.
        # @returns [Array<Float, nil>] the slowdown and a nil error
        def slowdown(baseline)
          if baseline.central_tendency > central_tendency
            [baseline.central_tendency.to_f / central_tendency, nil]
          else
            [central_tendency.to_f / baseline.central_tendency, nil]
          end
        end

        def speedup(baseline)
          baseline.slowdown(self)
        end

        def footer
          nil
        end
      end

    end
  end
end
