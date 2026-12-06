# frozen_string_literal: true

# End-to-end, dependency-free scenario for ParallelTests::RunCoordinator.
#
# It drives real child Ruby processes that coordinate through local registry
# files and process exit events. No test suite is ever started: each worker
# only registers itself, takes part in the preparation/completion barriers and
# records the actions it would perform around a test run.
#
# The narrative (mirroring the CI partial-group case):
#   * planned groups are 1, 3, 5; group 5 stops before entering the registry;
#   * groups 1 and 3 run in parallel; preparation happens exactly once and the
#     record names the run that actually took it;
#   * the actually-last finishing group (3, via exit/registry observation)
#     triggers teardown exactly once; the closed epoch still records absent 5;
#   * the highest group (5) joins again later as a new execution (new epoch):
#     the old barrier is not re-used and the stale absent marker is not applied
#     to the new run;
#   * two calls sharing TEST_ENV_NUMBER=2 keep distinct run identities;
#   * a preparation owner that dies mid-preparation lets a survivor take over
#     with a fencing token (or stop waiting with an explicit signal).
#
# Usage:
#   ruby spec/parallel_tests/coordinator_scenario.rb [--only NAME] [--report FILE] [--keep]
#   ruby spec/parallel_tests/coordinator_scenario.rb worker --role ROLE --dir DIR [...]

require "json"
require "optparse"
require "fileutils"
require "timeout"

LIB_DIR = File.expand_path("../../lib", __dir__)
$LOAD_PATH.unshift(LIB_DIR)
require "parallel_tests/run_coordinator"

RESULT_PREFIX = "@@RESULT@@"

module CoordinatorScenario
  module_function

  def monotonic_now
    Process.clock_gettime(Process::CLOCK_MONOTONIC)
  end

  def puts_progress(message)
    $stdout.puts("[scenario] #{message}")
    $stdout.flush
  end

  def record_action(dir, kind, coordinator, extra = {})
    FileUtils.mkdir_p(dir)
    entry = {
      "kind" => kind,
      "time" => ParallelTests::RunRegistry.now_iso,
      "session_id" => coordinator.session_id,
      "group" => coordinator.group,
      "run_id" => coordinator.run_id,
      "pid" => Process.pid,
      "token" => coordinator.active_token
    }.merge(extra)
    File.open(File.join(dir, "actions.log"), "a") { |io| io.puts(JSON.generate(entry)) }
    entry
  end

  def read_actions(dir)
    path = File.join(dir, "actions.log")
    return [] unless File.exist?(path)
    File.readlines(path, chomp: true).filter_map do |line|
      next if line.strip.empty?
      JSON.parse(line)
    rescue JSON::ParserError
      nil
    end
  end

  def wait_for_action(dir, kind, timeout: 15, session_id: nil)
    deadline = monotonic_now + timeout
    loop do
      action = read_actions(dir).reverse.find do |entry|
        entry["kind"] == kind && (session_id.nil? || entry["session_id"] == session_id)
      end
      return action if action
      raise "timed out waiting for action #{kind}" if monotonic_now > deadline
      sleep(0.02)
    end
  end

  def wait_for_terminal_group(coordinator, group, timeout: 20)
    deadline = monotonic_now + timeout
    loop do
      runs = coordinator.registry.runs_for_group(coordinator.session_id, group)
      return true if runs.any? { |run| ParallelTests::RunCoordinator::TERMINAL_STATUSES.include?(run["status"]) }
      raise "timed out waiting for group #{group} to finish" if monotonic_now > deadline
      sleep(0.02)
    end
  end

  def emit_result(payload)
    $stdout.puts(RESULT_PREFIX + JSON.generate(payload))
    $stdout.flush
  end

  # ---------------------------------------------------------------------------
  # Worker processes
  # ---------------------------------------------------------------------------

  def worker_options(argv)
    options = { planned: nil, work_sleep: 0.1, prep_work: 0.05, poll: 0.02, lease_stale: 1.0 }
    parser = OptionParser.new do |opts|
      opts.on("--dir DIR") { |value| options[:dir] = value }
      opts.on("--role ROLE") { |value| options[:role] = value }
      opts.on("--group GROUP") { |value| options[:group] = value }
      opts.on("--planned GROUPS") { |value| options[:planned] = value.split(",") }
      opts.on("--wait-for-group GROUP") { |value| options[:wait_for_group] = value }
      opts.on("--policy POLICY") { |value| options[:policy] = value.to_sym }
      opts.on("--work-sleep FLOAT", Float) { |value| options[:work_sleep] = value }
      opts.on("--prep-work FLOAT", Float) { |value| options[:prep_work] = value }
      opts.on("--poll FLOAT", Float) { |value| options[:poll] = value }
      opts.on("--lease-stale FLOAT", Float) { |value| options[:lease_stale] = value }
    end
    parser.parse!(argv)
    options
  end

  def run_worker(argv)
    options = worker_options(argv)
    raise "worker requires --dir" unless options[:dir]
    case options[:role]
    when "absent" then run_absent_worker(options)
    when "wave", "late", "dup" then run_participant_worker(options)
    when "prep-crash" then run_prep_crash_worker(options)
    when "prep-takeover", "prep-abort" then run_prep_survivor_worker(options)
    else raise "unknown worker role #{options[:role].inspect}"
    end
  end

  # Group 5 in the first wave: stops before it ever enters the registry.
  def run_absent_worker(options)
    puts "worker role=absent group=#{options[:group]}: stopping before entering coordinator"
    exit(0)
  end

  def build_coordinator(options)
    ParallelTests::RunCoordinator.new(
      dir: options[:dir],
      group_number: options[:group],
      planned_groups: options[:planned],
      heartbeat_interval: 0.2,
      poll_interval: options[:poll],
      lease_stale_after: options[:lease_stale]
    )
  end

  def run_participant_worker(options)
    coordinator = build_coordinator(options)
    coordinator.register!

    preparation = coordinator.prepare(timeout: 20, on_owner_dead: :takeover) do |current|
      record_action(options[:dir], "prep-done", current)
      sleep(options[:prep_work])
    end

    # Simulated test group execution (no real test suite).
    sleep(options[:work_sleep])

    if options[:wait_for_group]
      wait_for_terminal_group(coordinator, options[:wait_for_group])
      sleep(0.05)
    end

    completion = coordinator.complete!
    teardown = nil
    if completion.elected?
      teardown = coordinator.teardown(timeout: 20) do |current|
        record_action(options[:dir], "teardown-done", current)
        sleep(0.02)
      end
    end

    emit_result(
      role: options[:role],
      group: coordinator.group,
      run_id: coordinator.run_id,
      session_id: coordinator.session_id,
      preparation: preparation.to_h,
      completion: completion.to_h,
      teardown: teardown&.to_h
    )
    exit(0)
  rescue ParallelTests::RunCoordinator::PreparationOwnerFailed => e
    emit_result(
      role: options[:role], group: options[:group], stopped_waiting: true,
      reason: e.reason.to_s, owner_group: e.owner_group, owner_run_id: e.owner_run_id,
      error: e.message
    )
    exit(3)
  rescue StandardError => e
    emit_result(
      role: options[:role], group: options[:group], error: "#{e.class}: #{e.message}",
      backtrace: e.backtrace.first(8)
    )
    exit(2)
  end

  # Preparation owner that fails (hard process stop) right after preparation
  # started: the lease stays active but its pid disappears.
  def run_prep_crash_worker(options)
    coordinator = build_coordinator(options)
    coordinator.register!
    coordinator.prepare(timeout: 20, on_owner_dead: :takeover) do |current|
      record_action(options[:dir], "prep-started", current)
      $stdout.flush
      sleep(0.05)
      exit!(1)
    end
  end

  def run_prep_survivor_worker(options)
    coordinator = build_coordinator(options)
    coordinator.register!
    policy = options[:policy] || (options[:role] == "prep-abort" ? :abort : :takeover)
    preparation = coordinator.prepare(
      timeout: 15, poll_interval: 0.03, lease_stale_after: 0.5,
      on_owner_dead: policy
    ) do |current|
      record_action(options[:dir], "prep-done", current)
      sleep(0.05)
    end
    completion = coordinator.complete!
    emit_result(
      role: options[:role], group: coordinator.group, run_id: coordinator.run_id,
      session_id: coordinator.session_id, preparation: preparation.to_h, completion: completion.to_h
    )
    exit(0)
  rescue ParallelTests::RunCoordinator::PreparationOwnerFailed => e
    emit_result(
      role: options[:role], group: options[:group], stopped_waiting: true,
      reason: e.reason.to_s, owner_group: e.owner_group, owner_run_id: e.owner_run_id,
      error: e.message
    )
    exit(3)
  rescue StandardError => e
    emit_result(
      role: options[:role], group: options[:group], error: "#{e.class}: #{e.message}",
      backtrace: e.backtrace.first(8)
    )
    exit(2)
  end

  # ---------------------------------------------------------------------------
  # Driver (the coordinator-side scenario runner)
  # ---------------------------------------------------------------------------

  WorkerHandle = Struct.new(:pid, :log_path, :thread, keyword_init: true)

  def start_worker(dir, role, group, extra_args = [], name: nil)
    FileUtils.mkdir_p(File.join(dir, "logs"))
    log_path = File.join(dir, "logs", "#{name || role}-#{group}.log")
    command = [
      RbConfig.ruby, __FILE__, "worker",
      "--dir", dir, "--role", role, "--group", group, *extra_args
    ]
    pid = spawn(*command, out: log_path, err: [:child, :out])
    WorkerHandle.new(pid: pid, log_path: log_path)
  end

  def await_worker(handle, expected_exit: 0, timeout: 30)
    exitstatus = nil
    signaled = nil
    begin
      Timeout.timeout(timeout) do
        _pid, status = Process.wait2(handle.pid)
        exitstatus = status.exitstatus
        signaled = status.signaled? ? status.termsig : nil
      end
    rescue Timeout::Error
      begin
        Process.kill(:KILL, handle.pid)
      rescue StandardError
        nil
      end
      begin
        Process.wait(handle.pid)
      rescue StandardError
        nil
      end
      return { exit: nil, timed_out: true, result: read_worker_result(handle.log_path), log: handle.log_path }
    end
    {
      exit: exitstatus,
      signaled: signaled,
      expected: expected_exit,
      exit_ok: exitstatus == expected_exit,
      result: read_worker_result(handle.log_path),
      log: handle.log_path
    }
  end

  def read_worker_result(log_path)
    return nil unless File.exist?(log_path)
    lines = File.readlines(log_path, chomp: true)
    marker = lines.reverse.find { |line| line.start_with?(RESULT_PREFIX) }
    return nil unless marker
    JSON.parse(marker.delete_prefix(RESULT_PREFIX))
  rescue JSON::ParserError
    nil
  end

  def check(checks, name, condition, detail = nil)
    ok = condition ? true : false
    checks << { "name" => name, "ok" => ok, "detail" => detail }
    puts_progress("  #{ok ? "PASS" : "FAIL"} #{name}#{" -- #{detail.inspect}" unless detail.nil?}")
    ok
  end

  def run_scenario(name, dir)
    started = monotonic_now
    puts_progress("=== scenario: #{name} ===")
    checks = []
    detail = {}
    begin
      detail = SCENARIOS.fetch(name).call(checks, dir) || {}
    rescue StandardError => e
      check(checks, "scenario executed without raising", false, "#{e.class}: #{e.message}")
      puts e.backtrace.first(10).join("\n")
    end
    result = {
      "name" => name,
      "ok" => checks.all? { |check| check["ok"] },
      "duration_seconds" => (monotonic_now - started).round(3),
      "checks" => checks,
      "detail" => detail
    }
    puts_progress("=== #{name} #{result["ok"] ? "OK" : "FAILED"} (#{result["duration_seconds"]}s) ===")
    result
  end

  # Scenario 1+2 combined: planned [1,3,5], 5 absent before entry; parallel 1/3;
  # single preparation; last finisher triggers teardown; then real late join of
  # group 5 in a fresh epoch with correct barrier accounting.
  def scenario_partial_and_late_join(checks, dir)
    registry = ParallelTests::RunRegistry.new(dir)
    first_epoch = registry.plan!(["1", "3", "5"])

    absent = await_worker(start_worker(dir, "absent", "5", name: "absent-5"), expected_exit: 0)
    check(
      checks, "planned group 5 stops before entering (exit 0, no registry trace)",
      absent[:exit_ok] && registry.all_runs(first_epoch).empty?,
      "exit=#{absent[:exit]}"
    )

    worker1 = start_worker(dir, "wave", "1", ["--work-sleep", "0.15"], name: "wave-1")
    worker3 = start_worker(dir, "wave", "3", ["--wait-for-group", "1", "--work-sleep", "0.1"], name: "wave-3")
    result1 = await_worker(worker1, expected_exit: 0)
    result3 = await_worker(worker3, expected_exit: 0)

    check(
      checks, "groups 1 and 3 run to completion",
      result1[:exit_ok] && result3[:exit_ok],
      "w1=#{result1[:exit]} w3=#{result3[:exit]} logs=#{result1[:log]},#{result3[:log]}"
    )

    snapshot = registry.snapshot(first_epoch)
    check(
      checks, "only groups 1 and 3 registered actual runs",
      snapshot["runs"].map { |run| run["group"] }.sort == ['1', '3'],
      snapshot["runs"].map { |run| run["group"] }
    )
    check(
      checks, "planned roster keeps groups 1, 3, 5",
      snapshot["planned_groups"] == ['1', '3', '5'], snapshot["planned_groups"]
    )
    check(
      checks, "absent group 5 is computed from plan vs actual participation",
      snapshot["absent_groups"] == ['5'], snapshot["absent_groups"]
    )
    check(
      checks, "participating groups are exactly 1 and 3",
      snapshot["participating_groups"].sort == ['1', '3'], snapshot["participating_groups"]
    )

    actions = read_actions(dir)
    prep_actions = actions.select { |action| action["kind"] == "prep-done" && action["session_id"] == first_epoch }
    teardown_actions = actions.select { |action| action["kind"] == "teardown-done" && action["session_id"] == first_epoch }

    lease = snapshot["preparation"]
    check(
      checks, "preparation lease reached done exactly once",
      lease["state"] == "done" && lease["token"] == 1, lease["state"]
    )
    check(
      checks, "preparation action was executed exactly once in the wave",
      prep_actions.size == 1, "count=#{prep_actions.size}"
    )
    check(
      checks, "the record names the run that actually took preparation",
      lease["result_run_id"] && prep_actions.first && lease["result_run_id"] == prep_actions.first["run_id"] &&
        snapshot["preparer"] && snapshot["preparer"]["run_id"] == lease["result_run_id"],
      { owner: lease["result_run_id"], action_run: prep_actions.first&.dig("run_id") }
    )
    check(
      checks, "preparer is one of the live participants (group 1 or 3)",
      ['1', '3'].include?(lease["result_group"]), lease["result_group"]
    )

    teardown = snapshot["teardown"]
    check(checks, "teardown lease reached done", teardown["state"] == "done", teardown["state"])
    check(checks, "teardown action executed exactly once", teardown_actions.size == 1, "count=#{teardown_actions.size}")
    w1_elected = result1[:result]&.dig("completion", "elected_teardown")
    w3_elected = result3[:result]&.dig("completion", "elected_teardown")
    w3_run_id = result3[:result]&.dig("run_id")
    teardown_owner_ok = teardown["result_group"] == "3" && w3_elected == true && w1_elected == false &&
      teardown["result_run_id"] == w3_run_id
    check(
      checks, "the actually-last completing group (3) owns teardown", teardown_owner_ok,
      { owner_group: teardown["result_group"], w3_elected: w3_elected, w1_elected: w1_elected }
    )
    check(
      checks, "epoch is closed and the absent-5 record is persisted in session.json",
      snapshot["phase"] == "closed" && registry.session(first_epoch)["absent_groups"] == ['5'],
      snapshot["phase"]
    )
    check(
      checks, "event trail records registration and epoch closure with absence",
      registry.events(first_epoch).map { |event| event["type"] }.include?("epoch_closed") &&
        registry.events(first_epoch).find { |event| event["type"] == "epoch_closed" }["absent_groups"] == ['5']
    )

    # --- Late join of the highest-numbered workstation as a later execution ---
    late = start_worker(dir, "late", "5", ["--planned", "5", "--work-sleep", "0.1"], name: "late-5")
    late_result = await_worker(late, expected_exit: 0)
    check(
      checks, "late group 5 process joins and finishes successfully", late_result[:exit_ok],
      "exit=#{late_result[:exit]} log=#{late_result[:log]}"
    )

    second_epoch = late_result[:result]&.dig("session_id")
    check(
      checks, "the late execution starts a fresh epoch instead of reopening the closed wave",
      second_epoch && second_epoch != first_epoch && registry.session(second_epoch)["phase"] == "closed",
      { first: first_epoch, second: second_epoch }
    )

    late_snapshot = registry.snapshot(second_epoch)
    check(
      checks, "the new barrier counts only the new group-5 run (not the old 1/3 runs)",
      late_snapshot["runs"].size == 1 && late_snapshot["runs"].first["group"] == "5" &&
        late_snapshot["absent_groups"] == [],
      { runs: late_snapshot["runs"].map { |run| run["group"] }, absent: late_snapshot["absent_groups"] }
    )
    check(
      checks, "the stale absent-5 marker from wave one is not applied to the new group-5 action",
      registry.session(first_epoch)["absent_groups"] == ['5'] &&
        registry.session(second_epoch)["absent_groups"] == [] &&
        late_snapshot["teardown"]["result_group"] == "5",
      { old_absent: registry.session(first_epoch)["absent_groups"], new_absent: registry.session(second_epoch)["absent_groups"] }
    )
    check(
      checks, "the new epoch's barrier closed and its own teardown fired once",
      late_snapshot["phase"] == "closed" && late_snapshot["teardown"]["state"] == "done" &&
        read_actions(dir).one? { |action| action["kind"] == "teardown-done" && action["session_id"] == second_epoch }
    )
    check(
      checks, "both epochs remain queryable as separate historical records",
      registry.sessions.map { |session| session["session_id"] }.sort == [first_epoch, second_epoch].sort &&
        registry.sessions.size == 2
    )

    {
      dir: dir, first_epoch: first_epoch, second_epoch: second_epoch,
      worker1_run: result1[:result]&.dig("run_id"), worker3_run: result3[:result]&.dig("run_id"),
      late5_run: late_result[:result]&.dig("run_id")
    }
  end

  # Two concurrent calls with the same TEST_ENV_NUMBER rely on their own run id.
  def scenario_duplicate_numbers(checks, dir)
    registry = ParallelTests::RunRegistry.new(dir)
    handle_a = start_worker(dir, "dup", "2", ["--planned", "2", "--work-sleep", "0.25"], name: "dup-a")
    handle_b = start_worker(dir, "dup", "2", ["--planned", "2", "--work-sleep", "0.1"], name: "dup-b")
    result_a = await_worker(handle_a, expected_exit: 0)
    result_b = await_worker(handle_b, expected_exit: 0)

    check(
      checks, "both same-numbered calls exit successfully",
      result_a[:exit_ok] && result_b[:exit_ok], "a=#{result_a[:exit]} b=#{result_b[:exit]}"
    )

    session_id = result_a[:result]&.dig("session_id")
    snapshot = registry.snapshot(session_id)
    group_two = snapshot["runs"].select { |run| run["group"] == "2" }
    run_ids = group_two.map { |run| run["run_id"] }
    result_run_ids = [result_a[:result]&.dig("run_id"), result_b[:result]&.dig("run_id")].compact
    check(
      checks, "same TEST_ENV_NUMBER=2 produces two distinct run identities",
      group_two.size == 2 && run_ids.uniq.size == 2 &&
        run_ids.sort == result_run_ids.sort && result_run_ids.size == 2,
      { records: run_ids, workers: result_run_ids }
    )
    check(
      checks, "each process record carries its own pid",
      group_two.map { |run| run["pid"] }.sort == [handle_a.pid, handle_b.pid].sort,
      { records: group_two.map { |run| run["pid"] }, spawned: [handle_a.pid, handle_b.pid] }
    )

    actions = read_actions(dir)
    prep_done = actions.select { |action| action["kind"] == "prep-done" && action["session_id"] == session_id }
    teardown_done = actions.select { |action| action["kind"] == "teardown-done" && action["session_id"] == session_id }
    check(checks, "duplicate numbers still elect a single preparation", prep_done.size == 1, "count=#{prep_done.size}")
    check(
      checks, "duplicate numbers still elect a single teardown by the last finisher",
      teardown_done.size == 1 && snapshot["teardown"]["state"] == "done", "count=#{teardown_done.size}"
    )
    elected = [result_a[:result]&.dig("completion", "elected_teardown"), result_b[:result]&.dig("completion", "elected_teardown")]
    check(
      checks, "exactly one of the duplicate runs owns the completion barrier",
      elected.one? && teardown_done.first["run_id"] ==
        [result_a[:result], result_b[:result]].find { |result| result&.dig("completion", "elected_teardown") }&.dig("run_id")
    )

    { dir: dir, session_id: session_id, run_ids: run_ids }
  end

  # Preparation owner dies after claiming the lease: survivor detects the exit
  # and takes over with a new fencing token; preparation completes once.
  def scenario_prep_takeover(checks, dir)
    registry = ParallelTests::RunRegistry.new(dir)
    session_id = registry.plan!(["1", "3"])

    crash = start_worker(dir, "prep-crash", "1", name: "crash-1")
    started = wait_for_action(dir, "prep-started", timeout: 20)
    check(checks, "preparation owner signalled it started before failing", !started.nil?, started)

    survivor = start_worker(dir, "prep-takeover", "3", ["--policy", "takeover"], name: "takeover-3")
    crash_result = await_worker(crash, expected_exit: 1)
    survivor_result = await_worker(survivor, expected_exit: 0)

    check(
      checks, "the failing preparation owner exits non-zero (hard stop)", crash_result[:exit] == 1,
      "exit=#{crash_result[:exit]}"
    )
    check(
      checks, "the surviving run takes over and exits successfully", survivor_result[:exit_ok],
      "exit=#{survivor_result[:exit]} log=#{survivor_result[:log]}"
    )

    snapshot = registry.snapshot(session_id)
    lease = snapshot["preparation"]
    survivor_run_id = survivor_result[:result]&.dig("run_id")
    crash_run = snapshot["runs"].find { |run| run["group"] == "1" }

    check(
      checks, "preparation ends done under the survivor's identity",
      lease["state"] == "done" && lease["result_group"] == "3" && lease["result_run_id"] == survivor_run_id,
      { state: lease["state"], owner: lease["result_run_id"], survivor: survivor_run_id }
    )
    check(
      checks, "the takeover used a new fencing token (token 2 after owner token 1)",
      lease["token"] == 2, "token=#{lease["token"]}"
    )
    takeover_attempt = lease["attempts"].find { |attempt| attempt["from_run_id"] == crash_run&.dig("run_id") && attempt["token"] == 2 }
    check(
      checks, "attempt history records the takeover from the dead owner run",
      takeover_attempt && takeover_attempt["run_id"] == survivor_run_id &&
        takeover_attempt["from_token"] == 1,
      lease["attempts"]
    )
    prep_done = read_actions(dir).select { |action| action["kind"] == "prep-done" && action["session_id"] == session_id }
    check(
      checks, "the successful preparation action is recorded exactly once by the takeover owner",
      prep_done.size == 1 && prep_done.first["run_id"] == survivor_run_id && prep_done.first["token"] == 2,
      prep_done.map { |action| [action["group"], action["run_id"], action["token"]] }
    )
    check(
      checks, "the dead owner run is reaped as lost via exit/liveness detection",
      crash_run && crash_run["status"] == "lost", crash_run&.dig("status")
    )
    check(
      checks, "event log contains a preparation_takeover event",
      registry.events(session_id).any? { |event| event["type"] == "preparation_takeover" && event["from_run_id"] == crash_run&.dig("run_id") }
    )
    check(
      checks, "survivor result reports the takeover",
      survivor_result[:result]&.dig("preparation", "taken_over") == true &&
        survivor_result[:result]&.dig("preparation", "status") == "prepared"
    )

    { dir: dir, session_id: session_id, crash_run: crash_run&.dig("run_id"), survivor_run: survivor_run_id }
  end

  # Same failure, but the remaining run is configured to stop waiting: it gets
  # an explicit owner-failed signal instead of hanging or taking over.
  def scenario_prep_abort(checks, dir)
    registry = ParallelTests::RunRegistry.new(dir)
    session_id = registry.plan!(["1", "3"])

    crash = start_worker(dir, "prep-crash", "1", name: "crash-1")
    wait_for_action(dir, "prep-started", timeout: 20)
    waiter = start_worker(dir, "prep-abort", "3", ["--policy", "abort"], name: "abort-3")
    crash_result = await_worker(crash, expected_exit: 1)
    waiter_result = await_worker(waiter, expected_exit: 3)

    check(checks, "the failing owner exits non-zero", crash_result[:exit] == 1, "exit=#{crash_result[:exit]}")
    check(
      checks, "the waiting run stops with the explicit expected exit code 3", waiter_result[:exit] == 3,
      "exit=#{waiter_result[:exit]} log=#{waiter_result[:log]}"
    )
    marker = waiter_result[:result] || {}
    check(
      checks, "the waiter receives a clear owner-failed signal naming the dead group",
      marker["stopped_waiting"] == true && marker["reason"] == "owner_died" && marker["owner_group"] == "1",
      marker
    )

    snapshot = registry.snapshot(session_id)
    check(
      checks, "preparation is not marked done and no success action was written",
      snapshot["preparation"]["state"] != "done" &&
        read_actions(dir).none? { |action| action["kind"] == "prep-done" && action["session_id"] == session_id }
    )

    { dir: dir, session_id: session_id, waiter_marker: marker }
  end

  SCENARIOS = {
    "partial_and_late_join" => ->(checks, dir) { scenario_partial_and_late_join(checks, dir) },
    "duplicate_numbers" => ->(checks, dir) { scenario_duplicate_numbers(checks, dir) },
    "prep_takeover" => ->(checks, dir) { scenario_prep_takeover(checks, dir) },
    "prep_abort" => ->(checks, dir) { scenario_prep_abort(checks, dir) }
  }.freeze

  def driver_options(argv)
    options = { only: nil, report: nil, keep: false, root: File.expand_path("../../tmp/coordinator-scenario", __dir__) }
    parser = OptionParser.new do |opts|
      opts.on("--only NAME") { |value| options[:only] = value }
      opts.on("--report FILE") { |value| options[:report] = File.expand_path(value) }
      opts.on("--root DIR") { |value| options[:root] = File.expand_path(value) }
      opts.on("--keep") { options[:keep] = true }
    end
    parser.parse!(argv)
    options
  end

  def run_driver(argv)
    options = driver_options(argv)
    names = options[:only] ? [options[:only]] : SCENARIOS.keys
    unknown = names - SCENARIOS.keys
    unless unknown.empty?
      warn "unknown scenario(s): #{unknown.join(", ")}; available: #{SCENARIOS.keys.join(", ")}"
      return 2
    end

    FileUtils.mkdir_p(options[:root])
    run_root = File.join(options[:root], "run-#{Time.now.strftime("%Y%m%d-%H%M%S")}-#{Process.pid}")
    FileUtils.mkdir_p(run_root)
    puts_progress("registry root: #{run_root}")

    started_at = Time.now.utc.iso8601(6)
    results = names.map do |name|
      scenario_dir = File.join(run_root, name)
      FileUtils.mkdir_p(scenario_dir)
      run_scenario(name, scenario_dir)
    end
    all_ok = results.all? { |result| result["ok"] }

    report = {
      "started_at" => started_at,
      "finished_at" => Time.now.utc.iso8601(6),
      "ruby" => RUBY_VERSION,
      "platform" => RbConfig::CONFIG["host_os"],
      "run_root" => run_root,
      "ok" => all_ok,
      "scenarios" => results
    }
    if options[:report]
      FileUtils.mkdir_p(File.dirname(options[:report]))
      File.write(options[:report], JSON.pretty_generate(report))
      puts_progress("report written: #{options[:report]}")
    end

    puts_progress(all_ok ? "ALL SCENARIOS PASSED" : "SOME SCENARIOS FAILED")
    if all_ok && !options[:keep]
      FileUtils.remove_entry(run_root)
    else
      puts_progress("artifacts retained under: #{run_root}")
    end
    all_ok ? 0 : 1
  end

  def main(argv)
    if argv.first == "worker"
      run_worker(argv[1..])
      0
    else
      run_driver(argv)
    end
  rescue SystemExit => e
    raise if e.status.nil? || e.status == 0
    e.status
  rescue StandardError => e
    warn("coordinator scenario runner crashed: #{e.class}: #{e.message}")
    warn(e.backtrace.first(15).join("\n"))
    1
  end
end

if __FILE__ == $PROGRAM_NAME
  exit CoordinatorScenario.main(ARGV)
end
