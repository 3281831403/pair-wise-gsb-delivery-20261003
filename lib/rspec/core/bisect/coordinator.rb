RSpec::Support.require_rspec_core "bisect/shell_command"
RSpec::Support.require_rspec_core "bisect/example_minimizer"
RSpec::Support.require_rspec_core "bisect/flaky_example_minimizer"
RSpec::Support.require_rspec_core "bisect/utilities"
RSpec::Support.require_rspec_core "formatters/bisect_progress_formatter"

module RSpec
  module Core
    module Bisect
      # The main entry point into the bisect logic. Coordinates among:
      #   - Bisect::ShellCommand: Generates shell commands to run spec subsets
      #   - Bisect::ExampleMinimizer: Contains the core bisect logic.
      #   - A bisect runner: runs a set of examples and returns the results.
      #   - A bisect formatter: provides progress updates to the user.
      # @private
      class Coordinator
        def self.bisect_with(spec_runner, original_cli_args, formatter, **options)
          new(spec_runner, original_cli_args, formatter, options).bisect
        end

        def initialize(spec_runner, original_cli_args, formatter, options = {})
          @spec_runner   = spec_runner
          @shell_command = ShellCommand.new(original_cli_args)
          @notifier      = Bisect::Notifier.new(formatter)
          @flaky         = options[:flaky] == true
          @verification  = options[:verification]
        end

        def bisect
          repro = start_bisect_runner do |runner|
            minimizer = build_minimizer(runner)

            gracefully_abort_on_sigint(minimizer)
            minimizer.find_minimal_repro
            publish_evidence_report(minimizer)
            minimizer.repro_command_for_currently_needed_ids
          end

          @notifier.publish(:bisect_repro_command, :repro => repro)

          true
        rescue BisectFailedError => e
          @notifier.publish(:bisect_failed, :failure_explanation => e.message)
          false
        ensure
          @notifier.publish(:close)
        end

      private

        def build_minimizer(runner)
          if @flaky
            FlakyExampleMinimizer.new(
              @shell_command, runner, @notifier,
              @verification || Bisect::RunVerification.default
            )
          else
            ExampleMinimizer.new(@shell_command, runner, @notifier)
          end
        end

        def publish_evidence_report(minimizer)
          return unless minimizer.respond_to?(:evidence_report)
          return if minimizer.inconclusive_subsets.empty?

          @notifier.publish(
            :bisect_evidence_report,
            :report => minimizer.evidence_report,
            :inconclusive_subsets => minimizer.inconclusive_subsets
          )
        end

        def start_bisect_runner(&block)
          klass = @spec_runner.configuration.bisect_runner_class
          klass.start(@shell_command, @spec_runner, &block)
        end

        def gracefully_abort_on_sigint(minimizer)
          trap('INT') do
            repro = minimizer.repro_command_for_currently_needed_ids
            @notifier.publish(:bisect_aborted, :repro => repro)
            exit(1)
          end
        end
      end
    end
  end
end
