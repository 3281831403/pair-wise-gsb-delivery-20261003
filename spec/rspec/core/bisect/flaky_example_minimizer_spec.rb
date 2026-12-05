require 'rspec/core/bisect/flaky_example_minimizer'
require 'rspec/core/bisect/shell_command'
require 'support/fake_bisect_runner'

module RSpec::Core
  RSpec.describe Bisect::FlakyExampleMinimizer do
    let(:all_ids) { %w[ 1.rb[1] 2.rb[1] 3.rb[1] 4.rb[1] 5.rb[1] 6.rb[1] 7.rb[1] 8.rb[1] ] }

    def build(runner, attempts: 3, budget: 1000, reporter: RSpec::Core::NullReporter)
      verification = Bisect::RunVerification.new(attempts, budget)
      shell_command = Bisect::ShellCommand.new([])
      described_class.new(shell_command, runner, reporter, verification)
    end

    it 'produces the same result as the single-measurement minimizer for a deterministic suite' do
      runner = FakeBisectRunner.new(
        all_ids, %w[ 2.rb[1] ], { "5.rb[1]" => %w[ 4.rb[1] ] }
      )

      minimizer = build(runner)
      minimizer.find_minimal_repro

      expect(minimizer.repro_command_for_currently_needed_ids).to eq(
        "rspec 2.rb[1] 4.rb[1] 5.rb[1]"
      )
      expect(minimizer.inconclusive_subsets).to be_empty
    end

    it 'only confirms a verdict after every attempt for a subset agrees' do
      runner = flaky_runner do |ids, attempt|
        ids.include?("3.rb[1]") && attempt > 1
      end

      minimizer = build(runner)
      minimizer.find_minimal_repro

      mixed = minimizer.evidence.runs_by_subset.values.any? do |outcomes|
        outcomes.map(&:verdict).uniq.sort == [:original_failure, :pass]
      end

      expect(mixed).to be(true)
      expect(minimizer.inconclusive_subsets).not_to be_empty
    end

    it 'never treats a subset with one original failure and two passes as proven removable' do
      runner = flaky_runner do |ids, attempt|
        ids.include?("3.rb[1]") && attempt == 1
      end

      minimizer = build(runner)
      minimizer.find_minimal_repro

      flaky_subset = minimizer.evidence.runs_by_subset.keys.find do |subset|
        minimizer.evidence.outcomes_for(subset).map(&:verdict).uniq.size > 1
      end

      expect(flaky_subset).not_to be_nil
      expect(minimizer.evidence.verdict_for(flaky_subset)).to eq(:inconclusive)
      expect(minimizer.inconclusive_subsets).to include(flaky_subset)
      expect(minimizer.currently_needed_ids).to include("3.rb[1]")
    end

    it 'advances the search when a subset reproduces the original failure on every attempt' do
      runner = FakeBisectRunner.new(
        all_ids, %w[ 2.rb[1] ], { "5.rb[1]" => %w[ 4.rb[1] ] }
      )

      minimizer = build(runner)
      minimizer.find_minimal_repro

      minimizer.evidence.runs_by_subset.each do |subset, outcomes|
        expect(minimizer.evidence.verdict_for(subset)).not_to eq(:inconclusive)
        expect(outcomes.size).to eq(3)
      end
    end

    it 'never runs a subset more than the configured number of attempts' do
      runner = flaky_runner { |_ids, attempt| attempt.even? }

      minimizer = build(runner, :attempts => 3)
      minimizer.find_minimal_repro

      minimizer.evidence.runs_by_subset.each_value do |outcomes|
        expect(outcomes.size).to be <= 3
      end
    end

    it 'stops once the total run budget is exhausted and keeps the last supported set' do
      runner = FakeBisectRunner.new(
        all_ids, %w[ 2.rb[1] ], { "5.rb[1]" => %w[ 4.rb[1] ] }
      )

      minimizer = build(runner, :budget => 3)
      minimizer.find_minimal_repro

      expect(minimizer.evidence.runs_used).to be <= 3
      expect(minimizer.currently_needed_ids).to include("2.rb[1]")
    end

    it 'records a different failure as :other_failure instead of the original failure' do
      runner = ScriptedRunner.new(all_ids, %w[ 2.rb[1] ]) do |ids|
        Bisect::ExampleSetDescriptor.new(ids, ids.include?("3.rb[1]") ? %w[ 7.rb[1] ] : [])
      end

      minimizer = build(runner)
      minimizer.find_minimal_repro

      verdicts = minimizer.evidence.runs_by_subset.values.flatten.map(&:verdict)
      expect(verdicts).to include(:other_failure)
      expect(verdicts).not_to include(:original_failure)
    end

    it 'keeps inconsistent ordering as inconclusive evidence rather than raising' do
      runner = ScriptedRunner.new(all_ids, %w[ 2.rb[1] ]) do |ids|
        Bisect::ExampleSetDescriptor.new(ids.reverse, [])
      end

      minimizer = build(runner)
      minimizer.find_minimal_repro

      verdicts = minimizer.evidence.runs_by_subset.values.flatten.map(&:verdict)
      expect(verdicts).to include(:inconsistent_order)
      expect(minimizer.inconclusive_subsets).not_to be_empty
    end

    it 'retains raw runner results on every outcome for troubleshooting' do
      runner = ScriptedRunner.new(all_ids, %w[ 2.rb[1] ]) do |ids|
        Bisect::ExampleSetDescriptor.new(ids, ids.include?("3.rb[1]") ? %w[ 7.rb[1] ] : [])
      end

      minimizer = build(runner)
      minimizer.find_minimal_repro

      minimizer.evidence.runs_by_subset.values.flatten.each do |outcome|
        expect(outcome.results).to be_a(Bisect::ExampleSetDescriptor)
      end
    end

    it 'still raises a clear error when the original run has no failures' do
      runner = FakeBisectRunner.new(all_ids, [], {})
      minimizer = build(runner)

      expect { minimizer.find_minimal_repro }.to raise_error(
        Bisect::BisectFailedError, /No failures found/i
      )
    end

    it 'lists the per-run outcomes and re-runnable inconclusive subsets in the evidence report' do
      runner = flaky_runner { |ids, attempt| ids.include?("3.rb[1]") && attempt > 1 }
      minimizer = build(runner)
      minimizer.find_minimal_repro

      report = minimizer.evidence_report

      minimizer.inconclusive_subsets.each do |subset|
        expect(report).to include("inconclusive")
        minimizer.evidence.outcomes_for(subset).each do |outcome|
          expect(report).to include(outcome.verdict.to_s)
        end
      end
    end

    # A runner whose reproduction behavior is driven by the run attempt number,
    # allowing flapping suites to be scripted deterministically.
    def flaky_runner
      attempts = Hash.new(0)
      ScriptedRunner.new(all_ids, %w[ 2.rb[1] ]) do |ids|
        attempts[ids] += 1
        reproduced = yield(ids, attempts[ids])
        Bisect::ExampleSetDescriptor.new(ids, reproduced ? %w[ 2.rb[1] ] : [])
      end
    end

    class ScriptedRunner
      def initialize(all_ids, failed_ids, &block)
        @all_ids = all_ids
        @failed_ids = failed_ids
        @block = block
      end

      def self.name
        :scripted
      end

      def original_results
        Bisect::ExampleSetDescriptor.new(@all_ids, @failed_ids.dup)
      end

      def run(ids)
        @block.call(ids)
      end
    end
  end
end
