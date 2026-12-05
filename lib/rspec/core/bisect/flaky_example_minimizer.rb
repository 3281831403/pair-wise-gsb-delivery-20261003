RSpec::Support.require_rspec_core "bisect/utilities"

module RSpec
  module Core
    module Bisect
      # @private
      # An evidence-driven variant of {ExampleMinimizer} for suites that
      # contain flapping examples.
      #
      # Unlike the single-measurement minimizer, a single subset run that does
      # not reproduce the original failure is not treated as proof the subset
      # is irrelevant: the same subset is re-run up to
      # {RunVerification::MAX_ATTEMPTS_PER_SUBSET} times (bounded by an overall
      # run budget) and is only pruned once every observed run agrees. Mixed
      # or unusable results remain *inconclusive* and the implicated examples
      # are retained, so a flaky "one failure out of three" subset is never
      # reported as safely removable.
      class FlakyExampleMinimizer
        attr_reader :shell_command, :runner, :all_example_ids,
                    :failed_example_ids, :evidence, :verification
        attr_accessor :remaining_ids

        def initialize(shell_command, runner, notifier, verification = RunVerification.default)
          @shell_command = shell_command
          @runner        = runner
          @notifier      = notifier
          @verification  = verification
          @evidence      = EvidenceStore.new(verification.total_run_budget,
                                              verification.max_attempts)
        end

        def find_minimal_repro
          prep

          _, duration = track_duration do
            bisect(non_failing_example_ids)
          end

          notify(:bisect_complete, :duration => duration,
                                   :original_non_failing_count => non_failing_example_ids.size,
                                   :remaining_count => remaining_ids.size)

          remaining_ids + failed_example_ids
        end

        def bisect(candidate_ids)
          notify(:bisect_dependency_check_started)
          if confirmed_repro_for?([])
            notify(:bisect_dependency_check_failed)
            self.remaining_ids = []
            return
          end
          notify(:bisect_dependency_check_passed)

          bisect_over(candidate_ids)
        end

        def bisect_over(candidate_ids)
          return if candidate_ids.one?

          notify(
            :bisect_round_started,
            :candidate_range => example_range(candidate_ids),
            :candidates_count => candidate_ids.size
          )

          slice_size = (candidate_ids.length / 2.0).ceil
          lhs, rhs = candidate_ids.each_slice(slice_size).to_a

          # Each half is tested by running the suite *without* it: a
          # confirmed reproduction on that complement proves the half is not
          # needed and can be ignored, whereas a confirmed lack of
          # reproduction means the half contains a required example. Mixed
          # evidence keeps the half in place.
          lhs_verdict, lhs_duration = evaluate_removal_of(lhs)
          rhs_verdict, rhs_duration = evaluate_removal_of(rhs)
          duration = lhs_duration + rhs_duration

          ids_to_ignore = if lhs_verdict == :confirmed_repro
                            lhs
                          elsif rhs_verdict == :confirmed_repro
                            rhs
                          end

          if ids_to_ignore
            # Only a half that is *proven* irrelevant is dropped. Everything
            # else (confirmed required or inconclusive) is retained.
            self.remaining_ids -= ids_to_ignore
            notify(
              :bisect_round_ignoring_ids,
              :ids_to_ignore => ids_to_ignore,
              :ignore_range => example_range(ids_to_ignore),
              :remaining_ids => remaining_ids,
              :duration => duration
            )
            bisect_over(candidate_ids - ids_to_ignore)
          else
            notify(
              :bisect_round_detected_multiple_culprits,
              :duration => duration
            )
            # Confirmed-repro halves are bisected further. Inconclusive halves
            # are kept whole: without enough evidence to trust a cut we must not
            # prune any of their members.
            bisect_over(lhs) if lhs_verdict == :confirmed_repro
            bisect_over(rhs) if rhs_verdict == :confirmed_repro
          end
        end

        def currently_needed_ids
          remaining_ids + failed_example_ids
        end

        def repro_command_for_currently_needed_ids
          return shell_command.repro_command_from(currently_needed_ids) if remaining_ids
          "(Not yet enough information to provide any repro command)"
        end

        # Subsets whose role could not be proven within the budget. Their
        # examples are kept in the repro command, but they are surfaced so the
        # operator can re-run them to gather more evidence.
        def inconclusive_subsets
          evidence.runs_by_subset.keys.select do |subset|
            evidence.verdict_for(subset) == :inconclusive
          end
        end

        # A human-readable summary of every run performed. This complements
        # (never replaces) the raw output produced by the bisect runner.
        def evidence_report
          lines = []
          evidence.runs_by_subset.each do |subset, outcomes|
            lines << "#{describe_subset(subset)}: #{describe_outcomes(outcomes)} " \
                      "=> #{evidence.verdict_for(subset)}"
          end
          lines.join("\n")
        end

        # @private
        # Convenience class for describing a subset of the candidate examples
        ExampleRange = Struct.new(:start, :finish) do
          def description
            if start == finish
              "example #{start}"
            else
              "examples #{start}-#{finish}"
            end
          end
        end

      private

        def evaluate_removal_of(candidate_half)
          # The subset that remains after removing this half is what we
          # actually run; its verdict tells us whether the removed half was
          # necessary.
          track_duration do
            run_until_confirmed(remaining_ids - candidate_half)
          end
        end

        def describe_subset(subset)
          if subset.empty?
            "empty subset"
          else
            shell_command.repro_command_from(subset + failed_example_ids)
          end
        end

        def describe_outcomes(outcomes)
          outcomes.map { |outcome| outcome.verdict.to_s }.join(", ")
        end

        def example_range(ids)
          ExampleRange.new(
            non_failing_example_ids.find_index(ids.first) + 1,
            non_failing_example_ids.find_index(ids.last) + 1
          )
        end

        def prep
          notify(:bisect_starting, :original_cli_args => shell_command.original_cli_args,
                                   :bisect_runner => runner.class.name)

          original_results    = nil
          _, duration = track_duration do
            original_results    = runner.original_results
            @all_example_ids    = original_results.all_example_ids
            @failed_example_ids = original_results.failed_example_ids
            @remaining_ids      = non_failing_example_ids
          end

          if @failed_example_ids.empty?
            raise BisectFailedError, "\n\nNo failures found. Bisect only works " \
                  "in the presence of one or more failing examples."
          else
            notify(:bisect_original_run_complete, :failed_example_ids => failed_example_ids,
                                                  :non_failing_example_ids => non_failing_example_ids,
                                                  :duration => duration)
          end
        end

        def non_failing_example_ids
          @non_failing_example_ids ||= all_example_ids - failed_example_ids
        end

        def confirmed_repro_for?(ids)
          run_until_confirmed(ids) == :confirmed_repro
        end

        # Runs the subset (re-running within the per-subset attempt limit and
        # the overall budget) until a verdict is confirmed or no further
        # evidence can be gathered. Inconclusive evidence is preserved rather
        # than treated as a pass or a failure.
        def run_until_confirmed(ids)
          until evidence.confirmed?(ids) || !evidence.can_rerun?(ids)
            run_once(ids)
          end
          evidence.verdict_for(ids)
        end

        def run_once(ids)
          ids_to_run = all_example_ids & (ids + failed_example_ids)
          notify(
            :bisect_individual_run_start,
            :command => shell_command.repro_command_from(ids_to_run),
            :ids_to_run => ids_to_run
          )

          outcome, duration = track_duration { build_outcome(ids_to_run) }
          evidence.record(ids, outcome)
          notify(:bisect_individual_run_complete, :duration => duration,
                                                :results => outcome.results,
                                                :verdict => outcome.verdict)
          outcome
        end

        def build_outcome(ids_to_run)
          results = runner.run(ids_to_run)

          if ordering_inconsistent?(results)
            RunOutcome.new(:inconsistent_order, results, nil)
          elsif reproduces_original_failure?(results)
            RunOutcome.new(:original_failure, results, nil)
          elsif results.failed_example_ids.empty?
            RunOutcome.new(:pass, results, nil)
          else
            # A different failure than the originals: keep the actual results
            # for the troubleshooter but do not count it as the original
            # failure.
            RunOutcome.new(:other_failure, results, nil)
          end
        rescue BisectFailedError => error
          RunOutcome.new(:runner_error, nil, error)
        end

        def reproduces_original_failure?(results)
          (failed_example_ids & results.failed_example_ids) == failed_example_ids
        end

        def ordering_inconsistent?(results)
          expected_order = all_example_ids & results.all_example_ids
          expected_order != results.all_example_ids
        end

        def track_duration
          start = ::RSpec::Core::Time.now
          [yield, ::RSpec::Core::Time.now - start]
        end

        def notify(*args)
          @notifier.publish(*args)
        end
      end
    end
  end
end
