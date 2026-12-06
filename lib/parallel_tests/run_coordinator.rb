# frozen_string_literal: true

require "json"
require "securerandom"
require "fileutils"
require "tmpdir"
require "socket"
require "time"

module ParallelTests
  # Coordinates the one-time preparation and teardown work that parallel test
  # groups need when only a subset of the planned groups actually start.
  #
  # The classic helpers `ParallelTests.first_process?` and
  # `ParallelTests.last_process?` decide roles purely from `TEST_ENV_NUMBER`.
  # That is still the right tool when every planned group starts, but on CI a
  # planned group can stop before it ever registers (a failed worker launch, a
  # partial shard run, a retried workstation) and two calls can even reuse the
  # same environment number.
  #
  # `RunCoordinator` keeps a local, file-backed record of the runs that actually
  # participated. Every process gets its own `run_id` (UUID + pid), so equal
  # `TEST_ENV_NUMBER` values never collide. Runs are grouped into epochs (one
  # coordination wave); preparation is claimed exactly once by the first live
  # participant and a completion barrier elects the actually-last finishing
  # run for teardown. Planned-but-absent groups stay in the epoch record so the
  # coordinator can still answer "which groups were planned but never showed
  # up". A later wave (for example the highest group joining late as a retry)
  # gets a fresh epoch and can never be counted into the closed previous wave.
  class RunCoordinator
    class Error < StandardError; end

    # Raised by `prepare(on_owner_dead: :abort)` when the run that owned the
    # one-time preparation dies before finishing it. Callers can use
    # `owner_group` / `owner_run_id` to decide whether to stop waiting.
    class PreparationOwnerFailed < Error
      attr_reader :owner_group, :owner_run_id, :reason

      def initialize(message, owner_group: nil, owner_run_id: nil, reason: :owner_died)
        super(message)
        @owner_group = owner_group
        @owner_run_id = owner_run_id
        @reason = reason
      end
    end

    # Raised when a lease token no longer matches the current owner, e.g. a
    # fenced-off stale owner tries to publish a result after a takeover.
    class LeaseLost < Error; end

    # Raised when a bounded wait for a barrier/lease elapses.
    class WaitTimeout < Error; end

    PREPARATION_POLICIES = [:takeover, :abort].freeze
    TERMINAL_STATUSES = ['completed', 'failed', 'lost', 'exited'].freeze
    ACTIVE_STATUSES = ['active'].freeze

    PreparationResult = Struct.new(
      :status, :ran, :taken_over, :owner_run_id, :owner_group, :token, :attempts,
      keyword_init: true
    )

    CompletionOutcome = Struct.new(
      :last, :elected_teardown, :session_id, :run_id,
      keyword_init: true
    ) do
      def last?
        last
      end

      def elected?
        elected_teardown
      end
    end

    attr_reader :dir, :registry, :session_id, :run_id, :group, :env_number, :pid,
                :planned_groups, :poll_interval, :lease_stale_after, :active_token

    def initialize(
      dir: nil,
      group_number: ENV["TEST_ENV_NUMBER"],
      run_id: ENV["PARALLEL_RUN_ID"],
      pid: Process.pid,
      planned_groups: ENV["PARALLEL_PLANNED_GROUPS"],
      poll_interval: 0.02,
      lease_stale_after: 2.0,
      heartbeat_interval: 1.0
    )
      @dir = File.expand_path(
        dir || ENV["PARALLEL_COORDINATOR_DIR"] ||
          File.join(Dir.tmpdir, "parallel_tests-run-coordinator")
      )
      @registry = RunRegistry.new(@dir)
      @env_number = group_number.to_s
      @group = RunRegistry.normalize_group(group_number)
      @run_id = run_id || SecureRandom.uuid
      @pid = pid.to_i
      @planned_groups = RunRegistry.normalize_groups(planned_groups)
      @poll_interval = poll_interval.to_f
      @lease_stale_after = lease_stale_after.to_f
      @heartbeat_interval = heartbeat_interval.to_f
      @heartbeat_thread = nil
      @heartbeat_alive = false
      @preparation_result = nil
      @active_token = nil
    end

    # Registers this process as an actual participating run. Joins the currently
    # recruiting epoch or starts a fresh epoch when the previous wave closed.
    def register!
      record = {
        "run_id" => @run_id,
        "group" => @group,
        "env_number" => @env_number,
        "pid" => @pid,
        "ppid" => Process.ppid,
        "host" => fetch_hostname,
        "status" => "active",
        "registered_at" => RunRegistry.now_iso,
        "heartbeat_at" => RunRegistry.now_iso,
        "finished_at" => nil,
        "exit_code" => nil,
        "reason" => nil,
        "metadata" => {}
      }
      @session_id = @registry.register_run!(record, planned_groups: @planned_groups)
      start_heartbeat if @heartbeat_interval > 0
      self
    end

    # Runs the one-time preparation `block` exactly once for the epoch.
    #
    # The first live run to claim the preparation lease executes the block;
    # every other run waits at the preparation barrier and then observes the
    # completed lease. If the claiming run dies (process exit / lost pid /
    # stale heartbeat), `on_owner_dead: :takeover` (the default) lets a
    # surviving run claim the lease with a new fencing token and run the block
    # once more to completion; `on_owner_dead: :abort` raises
    # `PreparationOwnerFailed` so the caller can stop waiting explicitly.
    def prepare(
      timeout: nil, poll_interval: @poll_interval, lease_stale_after: @lease_stale_after,
      on_owner_dead: :takeover, &block
    )
      raise Error, "register! before prepare" unless @session_id
      unless PREPARATION_POLICIES.include?(on_owner_dead)
        raise ArgumentError, "on_owner_dead must be one of #{PREPARATION_POLICIES.inspect}"
      end
      raise Error, "prepare requires a block" unless block

      return @preparation_result if @preparation_result

      deadline = timeout ? monotonic_now + timeout.to_f : nil
      loop do
        lease = @registry.preparation_lease(@session_id)
        state = lease["state"]

        if state == "done"
          @preparation_result = preparation_result_from_lease(lease, ran: false, taken_over: false)
          return @preparation_result
        end

        if state == "pending" || state == "failed" || lease.nil?
          claimed = @registry.claim_preparation!(@session_id, self, from_states: ['pending', 'failed'])
          if claimed
            return execute_preparation_block(claimed, block, taken_over: false)
          end
          sleep(poll_interval)
          next
        end

        if state == "active"
          if lease["owner_run_id"] == @run_id
            return execute_preparation_block(lease, block, taken_over: false)
          end

          owner = @registry.run(@session_id, lease["owner_run_id"])
          if @registry.owner_defunct?(owner, lease, lease_stale_after)
            @registry.reap_run!(@session_id, lease["owner_run_id"], reason: "preparation owner exited before completing")
            if on_owner_dead == :abort
              raise PreparationOwnerFailed.new(
                "preparation owner group=#{lease['owner_group']} run=#{lease['owner_run_id']} " \
                "pid=#{lease['owner_pid']} died before preparation finished; remaining runs should stop waiting",
                owner_group: lease["owner_group"],
                owner_run_id: lease["owner_run_id"],
                reason: :owner_died
              )
            end

            taken = @registry.take_over_preparation!(@session_id, self, stale_after: lease_stale_after)
            if taken
              return execute_preparation_block(taken, block, taken_over: true)
            end
          end

          sleep(poll_interval)
        end

        raise WaitTimeout, "timed out waiting for preparation" if deadline && monotonic_now > deadline
      end
    end

    alias run_preparation prepare

    # The lease hash for this epoch's preparation (`state`, owner, token,
    # attempt history, ...).
    def preparation_lease
      @registry.preparation_lease(@session_id)
    end

    # The run record that actually completed preparation, or the current owner
    # while preparation is still in progress. This answers "who actually took
    # over the one-time preparation".
    def preparer
      lease = preparation_lease
      run_id = lease["result_run_id"] || lease["owner_run_id"]
      @registry.run(@session_id, run_id) if run_id
    end

    # Marks this run finished. The returned outcome tells the caller whether it
    # is the actually-last participating run and therefore owns the one-time
    # teardown lease.
    def complete!(status: "completed", exit_code: 0, reason: nil)
      raise Error, "register! before complete!" unless @session_id
      stop_heartbeat
      @registry.complete_run!(@session_id, @run_id, status: status, exit_code: exit_code, reason: reason)
      @registry.evaluate_barrier!(@session_id, @run_id)
    end

    alias finish! complete!

    def fail!(reason = nil, exit_code: 1)
      complete!(status: "failed", exit_code: exit_code, reason: reason)
    end

    # Runs the one-time teardown block. The barrier elects the last completing
    # run as the teardown owner; that run calls this method. Other runs may
    # call it too and simply observe the completed lease.
    def teardown(timeout: nil, &block)
      raise Error, "teardown requires a block" unless block
      lease = @registry.teardown_lease(@session_id)

      if lease["state"] == "done"
        return teardown_result_from_lease(lease, ran: false)
      end

      if lease["owner_run_id"] == @run_id && lease["state"] == "active"
        @active_token = lease["token"]
        block.call(self)
        final_lease = @registry.complete_teardown!(@session_id, self, @active_token)
        return teardown_result_from_lease(final_lease, ran: true)
      end

      deadline = timeout ? monotonic_now + timeout.to_f : nil
      loop do
        lease = @registry.teardown_lease(@session_id)
        return teardown_result_from_lease(lease, ran: false) if lease["state"] == "done"
        raise WaitTimeout, "timed out waiting for teardown" if deadline && monotonic_now > deadline
        sleep(@poll_interval)
      end
    end

    alias run_teardown teardown

    # The full participation record for this epoch: planned groups, actual
    # runs, participating/absent groups, leases and events.
    def snapshot
      @registry.snapshot(@session_id)
    end

    def record
      snapshot
    end

    def monotonic_now
      Process.clock_gettime(Process::CLOCK_MONOTONIC)
    end

    private

    def fetch_hostname
      Socket.gethostname
    rescue StandardError
      "unknown"
    end

    def start_heartbeat
      @heartbeat_alive = true
      @heartbeat_thread = Thread.new do
        while @heartbeat_alive
          sleep(@heartbeat_interval)
          break unless @heartbeat_alive
          @registry.touch_heartbeat!(@session_id, @run_id)
        end
      end
      @heartbeat_thread.name = "parallel-tests-coordinator-heartbeat" if @heartbeat_thread.respond_to?(:name=)
    end

    def stop_heartbeat
      @heartbeat_alive = false
      return unless @heartbeat_thread
      @heartbeat_thread.join(2)
      @heartbeat_thread.kill if @heartbeat_thread.alive?
      @heartbeat_thread = nil
    end

    def execute_preparation_block(lease, block, taken_over:)
      @active_token = lease["token"]
      block.call(self)
      final_lease = @registry.complete_preparation!(@session_id, self, @active_token)
      @preparation_result = preparation_result_from_lease(final_lease, ran: true, taken_over: taken_over)
      @preparation_result
    rescue StandardError => e
      @registry.fail_preparation!(@session_id, self, @active_token, e)
      raise
    end

    def preparation_result_from_lease(lease, ran:, taken_over:)
      PreparationResult.new(
        status: :prepared,
        ran: ran,
        taken_over: taken_over,
        owner_run_id: lease["result_run_id"] || lease["owner_run_id"],
        owner_group: lease["result_group"] || lease["owner_group"],
        token: lease["token"],
        attempts: lease["attempts"]
      )
    end

    def teardown_result_from_lease(lease, ran:)
      PreparationResult.new(
        status: :done,
        ran: ran,
        taken_over: false,
        owner_run_id: lease["result_run_id"] || lease["owner_run_id"],
        owner_group: lease["result_group"] || lease["owner_group"],
        token: lease["token"],
        attempts: lease["attempts"]
      )
    end
  end

  # File-backed registry for coordination epochs. All cross-process mutations
  # go through a `flock`-protected read-modify-write section; individual run
  # records are written atomically via temp-file + rename.
  class RunRegistry
    attr_reader :dir

    def initialize(dir)
      @dir = File.expand_path(dir)
      @locks_dir = File.join(@dir, "locks")
      @epochs_dir = File.join(@dir, "epochs")
      FileUtils.mkdir_p(@locks_dir)
      FileUtils.mkdir_p(@epochs_dir)
    end

    def self.now_iso
      Time.now.utc.iso8601(6)
    end

    def self.normalize_group(number)
      return "1" if number.nil?
      value = number.to_s.strip
      value.empty? ? "1" : value
    end

    def self.normalize_groups(groups)
      return nil if groups.nil?
      list = groups.is_a?(String) ? groups.split(",") : Array(groups)
      list.map { |group| normalize_group(group) }
    end

    # Writes the planned roster for a brand new coordination wave and returns
    # the new epoch id. Accepts `plan!([1, 3, 5])` or `plan!(planned_groups: [1, 3, 5])`.
    def plan!(groups = nil, planned_groups: nil)
      groups ||= planned_groups
      with_lock do
        session_id = SecureRandom.uuid
        create_epoch_layout(session_id)
        session = new_session(session_id, self.class.normalize_groups(groups))
        write_session(session_id, session)
        write_current(session_id)
        append_event_locked(session_id, "planned", planned_groups: session["planned_groups"])
        session_id
      end
    end

    def current_session_id
      current = read_json(current_path)
      current && current["session_id"]
    end

    def session(session_id)
      read_json(session_path(session_id))
    end

    # Every epoch ever created in this registry, oldest first. Closed epochs
    # stay on disk as the historical participation record.
    def sessions
      collected = Dir[File.join(@epochs_dir, "*", "session.json")].filter_map do |path|
        session_id = File.basename(File.dirname(path))
        read_json(session_path(session_id))
      end
      collected.sort_by { |session| session["created_at"].to_s }
    end

    def register_run!(record, planned_groups: nil)
      with_lock do
        session_id = current_session_id_locked
        session = session_id ? read_session(session_id) : nil

        if session.nil? || session["phase"] == "closed"
          wave_reason = session.nil? ? "first_registration" : "previous_epoch_closed"
          inherited_planned = session && session["planned_groups"]
          session_id = SecureRandom.uuid
          create_epoch_layout(session_id)
          session = new_session(session_id, self.class.normalize_groups(planned_groups) || inherited_planned)
          write_session(session_id, session)
          write_current(session_id)
          append_event_locked(
            session_id,
            "wave_started",
            planned_groups: session["planned_groups"],
            reason: wave_reason
          )
        end

        atomic_write_json(run_path(session_id, record["run_id"]), record)
        session = read_session(session_id)
        session["registered_run_ids"] = run_ids(session_id)
        write_session(session_id, session)
        append_event_locked(
          session_id,
          "registered",
          run_id: record["run_id"],
          group: record["group"],
          pid: record["pid"]
        )
        session_id
      end
    end

    def all_runs(session_id)
      Dir[File.join(runs_dir(session_id), "*.json")].filter_map { |path| read_json(path) }
        .sort_by { |run| run["registered_at"].to_s }
    end

    def run(session_id, run_id)
      return nil if run_id.nil?
      read_json(run_path(session_id, run_id))
    end

    def runs_for_group(session_id, group)
      group = self.class.normalize_group(group)
      all_runs(session_id).select { |run| run["group"] == group }
    end

    def events(session_id)
      path = events_path(session_id)
      return [] unless File.exist?(path)
      File.readlines(path, chomp: true).filter_map do |line|
        next if line.strip.empty?
        JSON.parse(line)
      rescue JSON::ParserError
        nil
      end
    end

    def preparation_lease(session_id)
      session = read_session(session_id)
      session && session["preparation"]
    end

    def teardown_lease(session_id)
      session = read_session(session_id)
      session && session["teardown"]
    end

    def claim_preparation!(session_id, coordinator, from_states:)
      with_lock do
        session = read_session(session_id)
        lease = session["preparation"]
        return nil unless lease && from_states.include?(lease["state"])
        apply_claim_locked(lease, coordinator, "preparation")
        session["preparation"] = lease
        write_session(session_id, session)
        append_event_locked(session_id, "preparation_claimed", claim_event_fields(coordinator, lease))
        lease
      end
    end

    def take_over_preparation!(session_id, coordinator, stale_after:)
      with_lock do
        session = read_session(session_id)
        lease = session["preparation"]
        return nil unless lease["state"] == "active"

        owner = run(session_id, lease["owner_run_id"])
        return nil if owner && !owner_defunct?(owner, lease, stale_after)

        previous = {
          "run_id" => lease["owner_run_id"],
          "group" => lease["owner_group"],
          "token" => lease["token"]
        }
        apply_claim_locked(lease, coordinator, "preparation")
        last_attempt = lease["attempts"].last
        if last_attempt
          last_attempt["result"] = "takeover"
          last_attempt["from_run_id"] = previous["run_id"]
          last_attempt["from_token"] = previous["token"]
        end
        session["preparation"] = lease
        write_session(session_id, session)
        append_event_locked(
          session_id,
          "preparation_takeover",
          claim_event_fields(coordinator, lease).merge("from_run_id" => previous["run_id"])
        )
        lease
      end
    end

    def complete_preparation!(session_id, coordinator, token)
      with_lock do
        session = read_session(session_id)
        lease = session["preparation"]
        ensure_lease_owner!(lease, coordinator, token, "preparation")
        lease["state"] = "done"
        lease["completed_at"] = now_iso
        lease["result_run_id"] = coordinator.run_id
        lease["result_group"] = coordinator.group
        close_attempt_locked(lease, coordinator, token, "prepared")
        session["preparation"] = lease
        write_session(session_id, session)
        append_event_locked(session_id, "preparation_completed", claim_event_fields(coordinator, lease))
        lease
      end
    end

    def fail_preparation!(session_id, coordinator, token, error)
      with_lock do
        session = read_session(session_id)
        lease = session["preparation"]
        if lease["owner_run_id"] == coordinator.run_id && lease["token"] == token
          lease["state"] = "failed"
          lease["failure"] = { "class" => error.class.name, "message" => error.message.to_s }
          close_attempt_locked(lease, coordinator, token, "failed")
          session["preparation"] = lease
          write_session(session_id, session)
          append_event_locked(
            session_id,
            "preparation_failed",
            claim_event_fields(coordinator, lease).merge("error" => error.message.to_s)
          )
        end
        lease
      end
    end

    def complete_run!(session_id, run_id, status:, exit_code:, reason:)
      run = run(session_id, run_id)
      return unless run
      run["status"] = status.to_s
      run["finished_at"] = now_iso
      run["exit_code"] = exit_code
      run["reason"] = reason
      atomic_write_json(run_path(session_id, run_id), run)
    end

    def touch_heartbeat!(session_id, run_id)
      path = run_path(session_id, run_id)
      run = read_json(path)
      return unless run
      run["heartbeat_at"] = now_iso
      atomic_write_json(path, run)
    end

    def reap_run!(session_id, run_id, reason: "process exited without deregistering")
      with_lock do
        reap_run_locked(session_id, run_id, reason)
      end
    end

    def reap_dead_runs!(session_id = current_session_id)
      return unless session_id
      with_lock { reap_dead_runs_locked(session_id) }
    end

    # All registered runs terminal -> close the barrier and elect the completing
    # run as the one-time teardown owner.
    def evaluate_barrier!(session_id, completing_run_id)
      with_lock do
        reap_dead_runs_locked(session_id)
        session = read_session(session_id)
        runs = all_runs(session_id)
        all_terminal = !runs.empty? && runs.all? { |run| RunCoordinator::TERMINAL_STATUSES.include?(run["status"]) }

        if all_terminal && session["phase"] == "recruiting"
          session["phase"] = "closing"
          lease = session["teardown"]
          elected = false
          if ['pending', 'failed'].include?(lease["state"])
            completing = runs.find { |run| run["run_id"] == completing_run_id }
            apply_claim_locked(lease, completing || completing_run_id, "teardown")
            session["teardown"] = lease
            elected = lease["owner_run_id"] == completing_run_id
          end
          session["registered_run_ids"] = runs.map { |run| run["run_id"] }
          write_session(session_id, session)
          append_event_locked(
            session_id,
            "barrier_closed",
            "run_ids" => runs.map { |run| run["run_id"] },
            "teardown_owner_run_id" => lease["owner_run_id"]
          )
          return RunCoordinator::CompletionOutcome.new(
            last: true,
            elected_teardown: elected,
            session_id: session_id,
            run_id: completing_run_id
          )
        end

        session["registered_run_ids"] = runs.map { |run| run["run_id"] }
        write_session(session_id, session)
        RunCoordinator::CompletionOutcome.new(
          last: false,
          elected_teardown: false,
          session_id: session_id,
          run_id: completing_run_id
        )
      end
    end

    def complete_teardown!(session_id, coordinator, token)
      with_lock do
        session = read_session(session_id)
        lease = session["teardown"]
        ensure_lease_owner!(lease, coordinator, token, "teardown")

        runs = all_runs(session_id)
        participating = ordered_groups(runs)
        planned = session["planned_groups"] || []
        absent = planned - participating

        lease["state"] = "done"
        lease["completed_at"] = now_iso
        lease["result_run_id"] = coordinator.run_id
        lease["result_group"] = coordinator.group
        close_attempt_locked(lease, coordinator, token, "done")

        session["teardown"] = lease
        session["phase"] = "closed"
        session["closed_at"] = now_iso
        session["participating_groups"] = participating
        session["absent_groups"] = absent
        write_session(session_id, session)
        append_event_locked(
          session_id,
          "epoch_closed",
          participating_groups: participating,
          absent_groups: absent,
          teardown_run_id: coordinator.run_id
        )
        lease
      end
    end

    # The coordinator-facing read model: planned vs actual participation plus
    # both lease states and the event trail.
    def snapshot(session_id)
      session = read_session(session_id)
      runs = all_runs(session_id)
      participating = ordered_groups(runs)
      planned = session["planned_groups"] || []
      preparation = session["preparation"]
      teardown = session["teardown"]

      {
        "session_id" => session_id,
        "phase" => session["phase"],
        "created_at" => session["created_at"],
        "closed_at" => session["closed_at"],
        "planned_groups" => planned,
        "participating_groups" => participating,
        "absent_groups" => planned - participating,
        "runs" => runs,
        "active_runs" => runs.select { |run| RunCoordinator::ACTIVE_STATUSES.include?(run["status"]) },
        "completed_runs" => runs.select { |run| run["status"] == "completed" },
        "failed_runs" => runs.select { |run| ['failed', 'lost'].include?(run["status"]) },
        "preparation" => preparation,
        "teardown" => teardown,
        "preparer" => run(session_id, preparation && (preparation["result_run_id"] || preparation["owner_run_id"])),
        "teardown_owner" => run(session_id, teardown && (teardown["result_run_id"] || teardown["owner_run_id"])),
        "events" => events(session_id)
      }
    end

    # True when the lease owner can no longer make progress: its process is
    # gone, or its heartbeat is older than `stale_after` (hung owner).
    def owner_defunct?(owner, _lease, stale_after)
      return true if owner.nil?
      return false if owner["pid"].to_i == Process.pid
      return true unless process_alive?(owner["pid"])
      heartbeat_stale?(owner, stale_after)
    end

    def process_alive?(pid)
      return false if pid.nil? || pid.to_i <= 0
      Process.kill(0, pid.to_i)
      true
    rescue Errno::ESRCH
      false
    rescue Errno::EPERM, NotImplementedError, ArgumentError, TypeError
      true
    end

    private

    def with_lock
      FileUtils.mkdir_p(@locks_dir)
      lock_path = File.join(@locks_dir, "registry.lock")
      File.open(lock_path, File::RDWR | File::CREAT, 0o644) do |lock_io|
        lock_io.flock(File::LOCK_EX)
        begin
          yield
        ensure
          lock_io.flock(File::LOCK_UN)
        end
      end
    end

    def current_path
      File.join(@dir, "current.json")
    end

    def current_session_id_locked
      current = read_json(current_path)
      current && current["session_id"]
    end

    def epoch_dir(session_id)
      File.join(@epochs_dir, session_id)
    end

    def runs_dir(session_id)
      File.join(epoch_dir(session_id), "runs")
    end

    def session_path(session_id)
      File.join(epoch_dir(session_id), "session.json")
    end

    def run_path(session_id, run_id)
      File.join(runs_dir(session_id), "#{run_id}.json")
    end

    def events_path(session_id)
      File.join(epoch_dir(session_id), "events.log")
    end

    def create_epoch_layout(session_id)
      FileUtils.mkdir_p(runs_dir(session_id))
    end

    def new_session(session_id, planned_groups)
      {
        "session_id" => session_id,
        "created_at" => now_iso,
        "phase" => "recruiting",
        "planned_groups" => planned_groups || [],
        "registered_run_ids" => [],
        "preparation" => initial_lease,
        "teardown" => initial_lease,
        "participating_groups" => [],
        "absent_groups" => [],
        "closed_at" => nil
      }
    end

    def initial_lease
      {
        "state" => "pending",
        "owner_run_id" => nil,
        "owner_group" => nil,
        "owner_pid" => nil,
        "token" => 0,
        "claimed_at" => nil,
        "completed_at" => nil,
        "result_run_id" => nil,
        "result_group" => nil,
        "failure" => nil,
        "attempts" => []
      }
    end

    def now_iso
      self.class.now_iso
    end

    def write_current(session_id)
      atomic_write_json(current_path, { "session_id" => session_id, "updated_at" => now_iso })
    end

    def write_session(session_id, session)
      atomic_write_json(session_path(session_id), session)
    end

    def read_session(session_id)
      read_json(session_path(session_id))
    end

    def read_json(path)
      return nil unless File.exist?(path)
      JSON.parse(File.read(path))
    rescue JSON::ParserError
      nil
    end

    def atomic_write_json(path, value)
      FileUtils.mkdir_p(File.dirname(path))
      # A fixed sibling temp name keeps the full path short enough for the
      # Windows MAX_PATH limit even with UUID epoch/run directories. Shared
      # state writes are serialized by the registry lock; each run file has a
      # single owning writer.
      tmp_path = "#{path}.tmp"
      File.write(tmp_path, JSON.pretty_generate(value))
      rename_with_retry(tmp_path, path)
    rescue StandardError
      File.unlink(tmp_path) if tmp_path && File.exist?(tmp_path)
      raise
    end

    def rename_with_retry(source, target, attempts: 10)
      index = 0
      while index < attempts
        begin
          File.rename(source, target)
          return
        rescue Errno::EACCES, Errno::EBUSY, Errno::EPERM
          raise if index == attempts - 1
          index += 1
          sleep(0.02 * index)
        end
      end
    end

    def run_ids(session_id)
      all_runs(session_id).map { |run| run["run_id"] }
    end

    def ordered_groups(runs)
      runs.map { |run| run["group"] }.uniq
    end

    def append_event_locked(session_id, type, fields = {})
      path = events_path(session_id)
      FileUtils.mkdir_p(File.dirname(path))
      event = {
        "seq" => next_event_seq_locked(session_id),
        "time" => now_iso,
        "type" => type
      }.merge(fields)
      File.open(path, "a") { |io| io.puts(JSON.generate(event)) }
    end

    def next_event_seq_locked(session_id)
      path = events_path(session_id)
      return 1 unless File.exist?(path)
      File.readlines(path).count + 1
    end

    def apply_claim_locked(lease, coordinator, _kind)
      run_id, group, pid =
        if coordinator.is_a?(RunCoordinator)
          [coordinator.run_id, coordinator.group, coordinator.pid]
        else
          [coordinator["run_id"], coordinator["group"], coordinator["pid"]]
        end
      lease["state"] = "active"
      lease["owner_run_id"] = run_id
      lease["owner_group"] = group
      lease["owner_pid"] = pid
      lease["token"] = lease["token"].to_i + 1
      lease["claimed_at"] = now_iso
      lease["attempts"] << attempt_entry(run_id, group, pid, lease["token"], "claim")
      lease
    end

    def attempt_entry(run_or_id, group = nil, pid = nil, token = nil, result = "claim")
      if run_or_id.is_a?(RunCoordinator)
        run_id = run_or_id.run_id
        group = run_or_id.group
        pid = run_or_id.pid
      elsif run_or_id.is_a?(Hash)
        run_id = run_or_id["run_id"]
        group ||= run_or_id["group"]
        pid ||= run_or_id["pid"]
      else
        run_id = run_or_id
      end
      {
        "run_id" => run_id, "group" => group, "pid" => pid,
        "token" => token, "at" => now_iso, "result" => result
      }
    end

    def close_attempt_locked(lease, coordinator, token, result)
      attempt = lease["attempts"].reverse.find do |entry|
        entry["run_id"] == coordinator.run_id && entry["token"] == token
      end
      if attempt
        attempt["result"] = result
        attempt["finished_at"] = now_iso
      end
    end

    def ensure_lease_owner!(lease, coordinator, token, kind)
      return if lease["owner_run_id"] == coordinator.run_id && lease["token"] == token && lease["state"] == "active"
      raise RunCoordinator::LeaseLost,
            "#{kind} lease token=#{token} is no longer held by run=#{coordinator.run_id} " \
            "(current owner=#{lease["owner_run_id"]} token=#{lease["token"]} state=#{lease["state"]})"
    end

    def claim_event_fields(coordinator, lease)
      {
        "run_id" => coordinator.run_id,
        "group" => coordinator.group,
        "pid" => coordinator.pid,
        "token" => lease["token"]
      }
    end

    def reap_dead_runs_locked(session_id)
      all_runs(session_id).each do |run|
        next unless RunCoordinator::ACTIVE_STATUSES.include?(run["status"])
        reap_run_locked(session_id, run["run_id"], "process exited without deregistering") unless process_alive?(run["pid"])
      end
    end

    def reap_run_locked(session_id, run_id, reason)
      run = run(session_id, run_id)
      return unless run && RunCoordinator::ACTIVE_STATUSES.include?(run["status"])
      run["status"] = "lost"
      run["finished_at"] = now_iso
      run["reason"] = reason
      atomic_write_json(run_path(session_id, run_id), run)
      append_event_locked(session_id, "run_lost", run_id: run_id, group: run["group"], pid: run["pid"], reason: reason)
    end

    def heartbeat_stale?(run, stale_after)
      return false if stale_after.nil? || stale_after.to_f <= 0
      heartbeat = run["heartbeat_at"]
      return true if heartbeat.nil?
      Time.now.utc - Time.iso8601(heartbeat) > stale_after.to_f
    rescue ArgumentError
      false
    end
  end
end
