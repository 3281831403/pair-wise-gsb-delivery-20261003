module RSpec
  module Core
    RSpec.describe Retry do
      let(:reporter) { Reporter.new(RSpec.configuration) }

      # Builds a group whose single example fails on its first attempt and
      # passes on every subsequent one, recording hook/instance details via
      # the supplied arrays.
      def flaky_group(metadata = { :retry => 1 }, &extra)
        runs = 0
        RSpec.describe do
          instance_exec(&extra) if extra
          it('flaky', metadata) do
            runs += 1
            raise 'retry me' if runs == 1
          end
        end
      end

      # Runs the provided group against an isolated reporter and returns the
      # example objects that were executed.
      def run_group(group)
        reporter.report(group.filtered_examples.size) do
          group.run(reporter)
        end
        group.examples
      end

      # A minimal formatter that records every notification it receives.
      def recording_reporter
        events = []
        listener = Object.new
        listener.define_singleton_method(:method_missing) do |name, notification|
          events << [name, notification.respond_to?(:attempt) ? notification.attempt : nil]
        end
        listener.define_singleton_method(:respond_to_missing?) { |*, _| true }
        reporter.register_listener(
          listener,
          :example_started, :example_finished, :example_passed, :example_failed,
          :attempt_started, :attempt_finished
        )
        [reporter, events]
      end

      describe "policy" do
        it "is disabled by default" do
          example = RSpec.describe.example
          policy = described_class.for(example, RSpec.configuration)
          expect(policy.enabled?).to be(false)
        end

        it "uses the global retry count when no metadata is given" do
          RSpec.configuration.retry_count = 2
          example = RSpec.describe.example
          policy = described_class.for(example, RSpec.configuration)
          expect(policy.max_attempts).to eq(2)
        end

        it "lets example metadata override the global retry count" do
          RSpec.configuration.retry_count = 2
          example = RSpec.describe.example('ex', :retry => 1)
          policy = described_class.for(example, RSpec.configuration)
          expect(policy.max_attempts).to eq(1)
        end

        it "accepts the :retries metadata alias" do
          example = RSpec.describe.example('ex', :retries => 3)
          policy = described_class.for(example, RSpec.configuration)
          expect(policy.max_attempts).to eq(3)
        end

        it "retries any failure when no failure conditions are configured" do
          policy = described_class.new(1)
          expect(policy.retryable?(RuntimeError.new)).to be(true)
          expect(policy.retryable?(nil)).to be(false)
        end

        it "only retries failures matching a configured exception class" do
          policy = described_class.new(1, [ArgumentError])
          expect(policy.retryable?(ArgumentError.new)).to be(true)
          expect(policy.retryable?(RuntimeError.new)).to be(false)
        end

        it "matches failures through a proc condition" do
          policy = described_class.new(1, [->(ex) { ex.message == 'retry me' }])
          expect(policy.retryable?(RuntimeError.new('retry me'))).to be(true)
          expect(policy.retryable?(RuntimeError.new('nope'))).to be(false)
        end

        it "matches failures through a symbol predicate" do
          exception_class = Class.new(RuntimeError) do
            def retriable?
              message == 'yes'
            end
          end
          policy = described_class.new(1, [:retriable?])
          expect(policy.retryable?(exception_class.new('yes'))).to be(true)
          expect(policy.retryable?(exception_class.new('no'))).to be(false)
        end
      end

      describe "running examples" do
        it "does not retry when the feature is disabled" do
          group = RSpec.describe do
            it('fails') { raise 'once' }
          end

          example = run_group(group).first

          expect(example.execution_result.status).to eq(:failed)
          expect(example.attempts_count).to eq(1)
          expect(example.retried?).to be(false)
        end

        it "retries a matching failure and reports the eventual success once" do
          group = flaky_group(:retry => 1, :retryable_failure => [RuntimeError])

          example = run_group(group).first

          expect(example.execution_result.status).to eq(:passed)
          expect(example.attempts_count).to eq(2)
          expect(example.attempts.map(&:status)).to eq([:failed, :passed])
          expect(example.attempts.first.exception.message).to eq('retry me')
          expect(example.execution_result).to equal(example.attempts.last)
        end

        it "uses a fresh example group instance for every attempt" do
          instances = []
          group = flaky_group(:retry => 1) { before { instances << object_id } }

          run_group(group)

          expect(instances.uniq.size).to eq(2)
        end

        it "does not carry instance variables from one attempt to the next" do
          seen = []
          runs = 0
          group = RSpec.describe do
            it('flaky', :retry => 1) do
              seen << (defined?(@temp) ? @temp : :undefined)
              @temp = :first_attempt_only
              runs += 1
              raise 'retry me' if runs == 1
            end
          end

          run_group(group)

          expect(seen).to eq([:undefined, :undefined])
        end

        it "runs example scoped after hooks for every attempt" do
          after_runs = []
          group = flaky_group(:retry => 1) { after { after_runs << object_id } }

          run_group(group)

          expect(after_runs.uniq.size).to eq(2)
        end

        it "runs context hooks only once at the group boundaries" do
          context_runs = []
          group = flaky_group(:retry => 1) do
            before(:context) { context_runs << :before }
            after(:context) { context_runs << :after }
          end

          run_group(group)

          expect(context_runs).to eq([:before, :after])
        end

        it "keeps context scoped state available across retries" do
          seen = []
          runs = 0
          group = RSpec.describe do
            before(:context) { @shared = :context_setup_value }

            it('flaky', :retry => 1) do
              seen << @shared
              runs += 1
              raise 'retry me' if runs == 1
            end
          end

          run_group(group)

          expect(seen).to eq([:context_setup_value, :context_setup_value])
        end

        it "does not retry a failure raised from a before hook" do
          body_runs = 0
          group = RSpec.describe do
            before { raise 'boom in setup' }

            it('setup failure', :retry => 1) do
              body_runs += 1
            end
          end

          example = run_group(group).first

          expect(example.attempts_count).to eq(1)
          expect(example.execution_result.status).to eq(:failed)
          expect(example.execution_result.exception.message).to eq('boom in setup')
          expect(body_runs).to eq(0)
        end

        it "does not retry failures whose type does not match the policy" do
          group = RSpec.describe do
            it('non retryable', :retry => 1, :retryable_failure => [ArgumentError]) do
              raise 'plain failure'
            end
          end

          example = run_group(group).first

          expect(example.attempts_count).to eq(1)
          expect(example.execution_result.status).to eq(:failed)
        end

        it "keeps a single example notification even when retried" do
          group = flaky_group

          _reporter, events = recording_reporter
          run_group(group)

          expect(events.map(&:first)).to eq([
            :example_started,
            :attempt_started, :attempt_finished,
            :attempt_started, :attempt_finished,
            :example_finished, :example_passed
          ])
        end

        it "emits no extra notifications for an example that passes first time" do
          group = RSpec.describe do
            it('passing') { }
          end

          _reporter, events = recording_reporter
          run_group(group)

          expect(events.map(&:first)).to eq([
            :example_started,
            :attempt_started, :attempt_finished,
            :example_finished, :example_passed
          ])
        end

        it "passes the 1 based attempt number with each notification" do
          group = flaky_group

          _reporter, events = recording_reporter
          run_group(group)

          attempts = events.select { |name, _| name == :attempt_started }.map(&:last)
          expect(attempts).to eq([1, 2])
        end
      end
    end
  end
end
