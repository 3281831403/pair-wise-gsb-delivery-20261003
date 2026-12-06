# frozen_string_literal: true

require "spec_helper"
require "json"
require "securerandom"

RSpec.describe ParallelTests::RunCoordinator do
  let(:registry_dir) { Dir.mktmpdir("pt-run-coordinator-") }

  after do
    FileUtils.rm_rf(registry_dir)
  end

  def registry
    ParallelTests::RunRegistry.new(registry_dir)
  end

  def coordinator(group: "1", run_id: SecureRandom.uuid, pid: Process.pid, **options)
    described_class.new(
      dir: registry_dir,
      group_number: group,
      run_id: run_id,
      pid: pid,
      heartbeat_interval: 0,
      poll_interval: 0.01,
      **options
    )
  end

  def dead_pid
    pid = spawn(RbConfig.ruby, "-e", "sleep 0.2")
    Process.wait(pid)
    pid
  end

  describe "planned roster vs actual participation record" do
    it "records planned groups and computes the absent groups from registrations" do
      registry.plan!(["1", "3", "5"])

      first = coordinator(group: "1")
      third = coordinator(group: "3")
      first.register!
      third.register!

      snapshot = first.snapshot
      expect(snapshot["planned_groups"]).to eq(['1', '3', '5'])
      expect(snapshot["participating_groups"]).to match_array(['1', '3'])
      expect(snapshot["absent_groups"]).to eq(['5'])
      expect(snapshot["runs"].map { |run| run["group"] }).to match_array(['1', '3'])
    end

    it "keeps the original env-number based helpers available" do
      ENV["TEST_ENV_NUMBER"] = "2"
      ENV["PARALLEL_TEST_GROUPS"] = "3"
      expect(ParallelTests.first_process?).to eq(false)
      expect(ParallelTests.last_process?).to eq(false)

      ENV["TEST_ENV_NUMBER"] = "3"
      expect(ParallelTests.last_process?).to eq(true)
    end
  end

  describe "run identity" do
    it "distinguishes two calls that use the same TEST_ENV_NUMBER by run id and pid" do
      first = coordinator(group: "2")
      second = coordinator(group: "2")
      first.register!
      second.register!

      expect(first.run_id).not_to eq(second.run_id)
      runs = registry.runs_for_group(first.session_id, "2")
      expect(runs.size).to eq(2)
      expect(runs.map { |run| run["run_id"] }).to contain_exactly(first.run_id, second.run_id)
      expect(registry.run(first.session_id, first.run_id)["pid"]).to eq(Process.pid)
    end
  end

  describe "preparation election" do
    it "runs the one-time preparation block exactly once across concurrent runs" do
      registry.plan!(["1", "2", "3", "4", "5"])
      call_count = 0
      count_mutex = Mutex.new
      coordinators = Array.new(5) { |index| coordinator(group: (index + 1).to_s) }

      results = coordinators.map do |current|
        Thread.new do
          current.register!
          current.prepare(timeout: 5) do
            count_mutex.synchronize { call_count += 1 }
            sleep(0.05)
          end
        end
      end.map(&:value)

      expect(call_count).to eq(1)
      ran_flags = results.map(&:ran)
      expect(ran_flags.count(true)).to eq(1)

      lease = registry.preparation_lease(coordinators.first.session_id)
      expect(lease["state"]).to eq("done")
      owner = coordinators.find { |current| current.run_id == lease["result_run_id"] }
      expect(owner).not_to be_nil
      expect(results.find(&:ran).owner_run_id).to eq(owner.run_id)
    end
  end

  describe "completion barrier and teardown election" do
    it "elects only the actually last completing run for the one-time teardown" do
      registry.plan!(["1", "3", "5"])
      first = coordinator(group: "1")
      third = coordinator(group: "3")
      first.register!
      third.register!

      first_outcome = first.complete!
      expect(first_outcome.last?).to eq(false)
      expect(first_outcome.elected?).to eq(false)

      third_outcome = third.complete!
      expect(third_outcome.last?).to eq(true)
      expect(third_outcome.elected?).to eq(true)

      teardown_runs = []
      third.teardown { teardown_runs << third.run_id }
      expect(teardown_runs).to eq([third.run_id])

      snapshot = third.snapshot
      expect(snapshot["phase"]).to eq("closed")
      expect(snapshot["absent_groups"]).to eq(['5'])
      expect(snapshot["teardown"]["state"]).to eq("done")
      expect(snapshot["teardown"]["result_run_id"]).to eq(third.run_id)
    end

    it "counts the highest group when it joins late but before the barrier closes" do
      registry.plan!(["1", "3", "5"])
      first = coordinator(group: "1")
      third = coordinator(group: "3")
      first.register!
      third.register!

      early_outcome = third.complete!
      expect(early_outcome.last?).to eq(false)

      fifth = coordinator(group: "5")
      fifth.register!
      expect(first.complete!.last?).to eq(false)

      last_outcome = fifth.complete!
      expect(last_outcome.last?).to eq(true)
      expect(last_outcome.elected?).to eq(true)
      fifth.teardown { nil }

      snapshot = fifth.snapshot
      expect(snapshot["participating_groups"].sort).to eq(['1', '3', '5'])
      expect(snapshot["absent_groups"]).to eq([])
      expect(snapshot["teardown"]["result_group"]).to eq("5")
    end
  end

  describe "epochs across later waves" do
    it "gives a late joining highest group a fresh epoch and keeps the old absence record" do
      registry.plan!(["1", "3", "5"])
      first = coordinator(group: "1")
      third = coordinator(group: "3")
      first.register!
      third.register!
      first.complete!
      third.complete!
      third.teardown { nil }
      first_epoch = third.session_id

      late_fifth = coordinator(group: "5", planned_groups: ["5"])
      late_fifth.register!
      expect(late_fifth.session_id).not_to eq(first_epoch)
      late_fifth.prepare { nil }
      late_outcome = late_fifth.complete!
      expect(late_outcome.last?).to eq(true)
      late_fifth.teardown { nil }

      epochs = registry.sessions
      expect(epochs.size).to eq(2)
      expect(registry.session(first_epoch)["absent_groups"]).to eq(['5'])
      expect(registry.session(late_fifth.session_id)["absent_groups"]).to eq([])
      expect(registry.snapshot(late_fifth.session_id)["runs"].size).to eq(1)
      expect(registry.snapshot(late_fifth.session_id)["teardown"]["result_group"]).to eq("5")
    end
  end

  describe "preparation owner failure" do
    it "lets a surviving run take over with a new fencing token" do
      registry.plan!(["1", "3"])
      dead_owner = coordinator(group: "1", pid: dead_pid, lease_stale_after: 0.2)
      dead_owner.register!
      claim = registry.claim_preparation!(dead_owner.session_id, dead_owner, from_states: ['pending', 'failed'])
      expect(claim["token"]).to eq(1)

      survivor = coordinator(group: "3", lease_stale_after: 0.2)
      survivor.register!
      prep_blocks = 0
      result = survivor.prepare(timeout: 5, on_owner_dead: :takeover) do
        prep_blocks += 1
      end

      expect(prep_blocks).to eq(1)
      expect(result.status).to eq(:prepared)
      expect(result.taken_over).to eq(true)
      expect(result.owner_run_id).to eq(survivor.run_id)
      expect(result.token).to eq(2)

      lease = registry.preparation_lease(survivor.session_id)
      expect(lease["state"]).to eq("done")
      expect(lease["result_run_id"]).to eq(survivor.run_id)
      dead_record = registry.run(survivor.session_id, dead_owner.run_id)
      expect(dead_record["status"]).to eq("lost")
      expect(registry.events(survivor.session_id).map { |event| event["type"] }).to include("preparation_takeover")
    end

    it "raises an explicit owner-failed signal when the policy is to stop waiting" do
      registry.plan!(["1", "3"])
      dead_owner = coordinator(group: "1", pid: dead_pid)
      dead_owner.register!
      registry.claim_preparation!(dead_owner.session_id, dead_owner, from_states: ['pending', 'failed'])

      survivor = coordinator(group: "3")
      survivor.register!
      block_called = false
      expect { survivor.prepare(timeout: 5, on_owner_dead: :abort) { block_called = true } }
        .to raise_error(ParallelTests::RunCoordinator::PreparationOwnerFailed) do |error|
        expect(error.owner_group).to eq("1")
        expect(error.owner_run_id).to eq(dead_owner.run_id)
        expect(error.reason).to eq(:owner_died)
      end
      expect(block_called).to eq(false)
      expect(registry.preparation_lease(survivor.session_id)["state"]).to eq("active")
    end
  end

  describe "subprocess scenario" do
    let(:scenario_script) { File.expand_path("coordinator_scenario.rb", __dir__) }

    def run_scenario_script(name)
      report = File.join(registry_dir, "report-#{name}.json")
      log = File.join(registry_dir, "scenario-#{name}.log")
      pid = spawn(
        RbConfig.ruby, scenario_script, "--only", name, "--report", report,
        out: log, err: [:child, :out]
      )
      _process, status = Process.wait2(pid)
      [status, report, log]
    end

    ['partial_and_late_join', 'duplicate_numbers', 'prep_takeover', 'prep_abort'].each do |name|
      it "drives the #{name} narrative with real parallel processes and local exit events" do
        status, report, log = run_scenario_script(name)
        expect(status.exitstatus).to eq(0), -> { File.read(log).lines.last(40).join }

        data = JSON.parse(File.read(report))
        scenario = data.fetch("scenarios").first
        next if scenario["ok"]
        failures = scenario["checks"]
          .reject { |check| check["ok"] }
          .map { |check| "#{check["name"]}: #{check["detail"].inspect}" }
          .join("\n")
        raise "subprocess scenario #{name} failed:\n#{failures}\n#{File.read(log).lines.last(40).join}"
      end
    end
  end
end
