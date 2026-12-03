require "spec_helper"

module Capistrano
  class DummyDeployAttemptEnhancements
    include TaskEnhancements
  end

  describe DeployAttempt do
    let(:enhancements) { DummyDeployAttemptEnhancements.new }
    let(:dsl) { Class.new.extend Capistrano::DSL }
    let(:runs) { [] }

    before do
      DeployAttempt.reset!
    end

    after do
      Rake::Task.clear
      DeployAttempt.reset!
    end

    def define_task(name, &block)
      record = runs
      Rake::Task.define_task(name) do
        record << name
        block.call if block
      end
    end

    def run_phase(name)
      Rake::Task[name].invoke
    end

    def rerun_phase(name)
      Rake::Task[name].reenable
      Rake::Task[name].invoke
    end

    describe "a hook shared by two phases via `after`" do
      before do
        define_task("release:check")
        define_task("phase_a")
        define_task("phase_b")
        enhancements.after("phase_a", "release:check")
        enhancements.after("phase_b", "release:check")
      end

      it "runs the hook exactly once per attempt and attributes results to each attempt", capture_io: true do
        run_phase("phase_a")
        run_phase("phase_b")

        expect(runs).to eq(%w(phase_a release:check phase_b))
        first_attempt = DeployAttempt.current
        expect(first_attempt.succeeded).to eq(%w(release:check))
        expect(first_attempt.incomplete).to be_empty

        second_attempt = DeployAttempt.restart!
        expect(second_attempt.id).not_to eq(first_attempt.id)
        expect(second_attempt.succeeded).to be_empty

        rerun_phase("phase_a")
        rerun_phase("phase_b")

        expect(runs).to eq(%w(phase_a release:check phase_b phase_a release:check phase_b))
        expect(second_attempt.succeeded).to eq(%w(release:check))
        expect(DeployAttempt.attempts).to eq([first_attempt])
        expect(first_attempt.succeeded).to eq(%w(release:check))
      end

      it "does not reset the invocation state of non-hook tasks on restart", capture_io: true do
        define_task("plain:once")
        run_phase("phase_a")
        Rake::Task["plain:once"].invoke

        DeployAttempt.restart!
        Rake::Task["plain:once"].invoke

        expect(runs).to eq(%w(phase_a release:check plain:once))
      end
    end

    describe "same-named hooks in different namespaces" do
      before do
        define_task("release:check")
        define_task("audit:check")
        define_task("phase_a")
        define_task("phase_b")
        enhancements.after("phase_a", "release:check")
        enhancements.after("phase_b", "audit:check")
      end

      it "tracks each namespaced hook independently", capture_io: true do
        run_phase("phase_a")
        run_phase("phase_b")

        expect(runs).to eq(%w(phase_a release:check phase_b audit:check))
        expect(DeployAttempt.current.succeeded).to eq(%w(release:check audit:check))

        DeployAttempt.restart!
        rerun_phase("phase_a")
        rerun_phase("phase_b")

        expect(runs).to eq(
          %w(phase_a release:check phase_b audit:check
             phase_a release:check phase_b audit:check)
        )
        expect(DeployAttempt.current.succeeded).to eq(%w(release:check audit:check))
      end
    end

    describe "a failing hook" do
      let(:failures) { [] }

      before do
        remaining_failures = failures
        define_task("release:check")
        define_task("release:verify") do
          raise "verification failed" if remaining_failures.empty?
        end
        define_task("phase_a")
        enhancements.after("phase_a", "release:check")
        enhancements.after("phase_a", "release:verify")
      end

      it "reports which hooks succeeded and which did not complete", capture_io: true do
        expect { run_phase("phase_a") }.to raise_error("verification failed")

        attempt = DeployAttempt.current
        expect(attempt.succeeded).to eq(%w(release:check))
        expect(attempt.failed).to eq(%w(release:verify))
        expect(attempt.incomplete).to eq(%w(release:verify))
      end

      it "does not leak stale results into the next attempt", capture_io: true do
        expect { run_phase("phase_a") }.to raise_error("verification failed")
        failed_attempt = DeployAttempt.current

        new_attempt = DeployAttempt.restart!
        expect(new_attempt.succeeded).to be_empty
        expect(new_attempt.failed).to be_empty
        expect(new_attempt.incomplete).to eq(%w(release:check release:verify))

        failures << :fixed
        rerun_phase("phase_a")

        expect(new_attempt.succeeded).to eq(%w(release:check release:verify))
        expect(new_attempt.failed).to be_empty
        expect(new_attempt.incomplete).to be_empty
        expect(failed_attempt.failed).to eq(%w(release:verify))
      end
    end

    describe "hooks registered via `before`" do
      before do
        define_task("release:prepare")
        define_task("phase_a")
        enhancements.before("phase_a", "release:prepare")
      end

      it "runs again for a new attempt", capture_io: true do
        run_phase("phase_a")
        DeployAttempt.restart!
        rerun_phase("phase_a")

        expect(runs).to eq(%w(release:prepare phase_a release:prepare phase_a))
      end
    end

    describe "circular hooks" do
      it "detects a cycle when hooks trigger each other via `after`", capture_io: true do
        define_task("shared:one")
        define_task("shared:two")
        define_task("phase_a")
        enhancements.after("phase_a", "shared:one")
        enhancements.after("shared:one", "shared:two")
        enhancements.after("shared:two", "shared:one")

        expect { run_phase("phase_a") }.to raise_error(
          DeployAttempt::CircularHookError,
          /shared:one => shared:two => shared:one/
        )
      end

      it "detects a cycle when a hook re-enters a running hook via `invoke`", capture_io: true do
        invoker = dsl
        define_task("shared:alpha") { invoker.invoke("shared:beta") }
        define_task("shared:beta") { invoker.invoke("shared:alpha") }
        define_task("phase_a")
        enhancements.after("phase_a", "shared:alpha")

        expect { run_phase("phase_a") }.to raise_error(
          DeployAttempt::CircularHookError,
          /shared:alpha/
        )
      end
    end
  end
end
