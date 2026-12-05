module Benchmark
  module IPS
    module Stats

      class Bootstrap
        include StatsMetric
        attr_reader :data, :error, :samples, :seed

        # @param seed [Integer, nil] when given, bootstrap resampling draws from
        #   an isolated Random seeded with this value, so the same samples and
        #   configuration always produce the same interval. When nil, the
        #   dependency keeps its legacy, unseeded behaviour.
        def initialize(samples, confidence, seed: nil)
          dependencies
          @iterations = 10_000
          @confidence = (confidence / 100.0).to_s
          @seed = seed
          @samples = samples
          @data = data_class.new({[0] => samples}, [1, samples.size])
          interval = @data.bootstrap_confidence_interval(*interval_arguments)
          @median = interval.median
          @error = interval.error
        end

        # Actual statistical method and the configuration it was run with.
        # @return [Hash] serialisable description of the computation.
        def stats_config
          {
            :method => :bootstrap,
            :confidence => (@confidence.to_f * 100),
            :iterations => @iterations,
            :seed => @seed,
          }
        end

        # Average stat value
        # @return [Float] central_tendency
        def central_tendency
          @median
        end

        # Determines how much slower this stat is than the baseline stat
        # if this average is lower than the faster baseline, higher average is better (e.g. ips) (calculate accordingly)
        # @param baseline [SD|Bootstrap] faster baseline
        # @returns [Array<Float, nil>] the slowdown and the error (not calculated for standard deviation)
        def slowdown(baseline)
          low, slowdown, high = baseline.data.bootstrap_quotient(*quotient_arguments)
          error = Timing.mean([slowdown - low, high - slowdown])
          [slowdown, error]
        end

        def speedup(baseline)
          baseline.slowdown(self)
        end

        def footer
          "with #{(@confidence.to_f * 100).round(1)}% confidence"
        end

        def dependencies
          return if defined?(Kalibera)
          require 'kalibera'
        rescue LoadError
          puts
          puts "Can't load the kalibera gem - this is required to use the :bootstrap stats options."
          puts "It's optional, so we don't formally depend on it and it isn't installed along with benchmark-ips."
          puts "You probably want to do something like 'gem install kalibera' to fix this."
          abort
        end

        private

        # The statistics backend. Exposed as a seam so that the optional
        # kalibera dependency can be replaced (for example in tests).
        def data_class
          Kalibera::Data
        end

        # Every resampling gets a brand new Random seeded from the same value.
        # The host process' global random state is therefore never touched,
        # and inserting or reordering other reports cannot advance a shared
        # stream and change this statistic. Returns nil for unseeded runs so
        # that the dependency keeps its original call contract.
        def build_rng
          return nil if @seed.nil?

          Random.new(@seed)
        end

        def interval_arguments
          arguments = [@iterations, @confidence]
          rng = build_rng
          arguments << rng if rng
          arguments
        end

        def quotient_arguments
          arguments = [@data, @iterations, @confidence]
          rng = build_rng
          arguments << rng if rng
          arguments
        end

      end

    end
  end
end
