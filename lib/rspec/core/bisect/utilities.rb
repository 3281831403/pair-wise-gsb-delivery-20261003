module RSpec
  module Core
    module Bisect
      # @private
      ExampleSetDescriptor = Struct.new(:all_example_ids, :failed_example_ids)

      # @private
      # Describes the outcome of a single run of a candidate subset.
      #
      # `verdict` is one of:
      #   - `:original_failure`  the original failing examples were reproduced
      #   - `:other_failure`     different example(s) failed (not the originals)
      #   - `:pass`              no examples failed
      #   - `:inconsistent_order` the runner returned the examples in a
      #                            different order than requested
      #   - `:runner_error`      the runner could not produce results
      RunOutcome = Struct.new(:verdict, :results, :error) do
        def reproduced_original_failure?
          verdict == :original_failure
        end

        def consistent?
          verdict != :inconsistent_order && verdict != :runner_error
        end
      end

      # @private
      # Collects the evidence gathered for each candidate subset and turns it
      # into a verdict. A subset is only considered "confirmed" once the same
      # verdict has been observed consistently; mixed results stay
      # `:inconclusive` until enough evidence is available or the budget runs
      # out.
      class EvidenceStore
        attr_reader :runs_by_subset, :total_run_budget, :runs_used,
                    :max_attempts_per_subset

        def initialize(total_run_budget,
                       max_attempts_per_subset = RunVerification::MAX_ATTEMPTS_PER_SUBSET)
          @runs_by_subset    = Hash.new { |hash, key| hash[key] = [] }
          @total_run_budget  = total_run_budget
          @runs_used         = 0
          @max_attempts_per_subset = max_attempts_per_subset
        end

        def record(subset, outcome)
          @runs_by_subset[subset.dup] << outcome
          @runs_used += 1
          outcome
        end

        def outcomes_for(subset)
          @runs_by_subset[subset]
        end

        def budget_remaining?
          @runs_used < @total_run_budget
        end

        def can_rerun?(subset)
          budget_remaining? && outcomes_for(subset).size < max_attempts_per_subset
        end

        # Returns `:confirmed_repro`, `:confirmed_no_repro` or
        # `:inconclusive`. A verdict is only confirmed when every observed run
        # is usable and the same verdict has been observed enough times to be
        # trusted (by default, agreement across the maximum number of
        # attempts). A single observation, any disagreement, or an unusable
        # run leaves the subset inconclusive, so a flaky "one failure out of
        # three" subset is never mistaken for proof.
        def verdict_for(subset)
          outcomes = outcomes_for(subset)
          return :inconclusive if outcomes.empty?
          return :inconclusive unless outcomes.all?(&:consistent?)

          verdicts = outcomes.map(&:verdict).uniq
          return :inconclusive if verdicts.size > 1
          return :inconclusive unless outcomes.size >= max_attempts_per_subset

          if verdicts.first == :original_failure
            :confirmed_repro
          else
            :confirmed_no_repro
          end
        end

        def confirmed?(subset)
          verdict_for(subset) != :inconclusive
        end
      end

      # @private
      # Holds the parameters and result of the evidence-based, flake-tolerant
      # bisection so the outcome (including inconclusive subsets that may be
      # worth re-running) can be reported without losing any raw evidence.
      RunVerification = Struct.new(:max_attempts, :total_run_budget) do
        MAX_ATTEMPTS_PER_SUBSET = 3
        DEFAULT_TOTAL_RUN_BUDGET = 1000

        def self.default
          new(MAX_ATTEMPTS_PER_SUBSET, DEFAULT_TOTAL_RUN_BUDGET)
        end
      end

      # @private
      class BisectFailedError < StandardError
        def self.for_failed_spec_run(spec_output)
          new("Failed to get results from the spec run. Spec run output:\n\n" +
              spec_output)
        end
      end

      # Wraps a `formatter` providing a simple means to notify it in place
      # of an `RSpec::Core::Reporter`, without involving configuration in
      # any way.
      # @private
      class Notifier
        def initialize(formatter)
          @formatter = formatter
        end

        def publish(event, *args)
          return unless @formatter.respond_to?(event)
          notification = Notifications::CustomNotification.for(*args)
          @formatter.__send__(event, notification)
        end
      end

      # Wraps a pipe to support sending objects between a child and
      # parent process. Where supported, encoding is explicitly
      # set to ensure binary data is able to pass from child to
      # parent.
      # @private
      class Channel
        if String.method_defined?(:encoding)
          MARSHAL_DUMP_ENCODING = Marshal.dump("").encoding
        end

        def initialize
          @read_io, @write_io = IO.pipe

          if defined?(MARSHAL_DUMP_ENCODING) && IO.method_defined?(:set_encoding)
            # Ensure the pipe can send any content produced by Marshal.dump
            @write_io.set_encoding MARSHAL_DUMP_ENCODING
          end
        end

        def send(message)
          packet = Marshal.dump(message)
          @write_io.write("#{packet.bytesize}\n#{packet}")
        end

        # rubocop:disable Security/MarshalLoad
        def receive
          packet_size = Integer(@read_io.gets)
          Marshal.load(@read_io.read(packet_size))
        end
        # rubocop:enable Security/MarshalLoad

        def close
          @read_io.close
          @write_io.close
        end
      end
    end
  end
end
