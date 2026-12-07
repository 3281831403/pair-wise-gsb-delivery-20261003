# frozen_string_literal: true

# These specs intentionally use an in-memory executor instead of spec_helper,
# so they can exercise ambiguous I/O outcomes without a database.

require 'que'
require 'time'
require 'minitest/autorun'

class FailureRegistrationSpecStore
  attr_reader :row, :write_attempts, :mutations, :reads, :events
  attr_accessor :register_modes, :read_modes, :now

  def initialize(row)
    @row             = row.dup
    @write_attempts  = 0
    @mutations       = 0
    @reads           = 0
    @events          = []
    @register_modes  = []
    @read_modes      = []
    @now             = Time.now
  end

  def execute(command, params = [])
    case command
    when :set_error_if_current
      register_failure(params)
    when :get_job_state
      read_job_state(params)
    else
      raise "Unexpected command: #{command.inspect}"
    end
  end

  private

  def next_mode(modes, default)
    mode = modes.shift
    mode.nil? ? default : mode
  end

  def register_failure(params)
    @write_attempts += 1
    period, message, backtrace, id, expected_count, expected_run_at = params
    mode = next_mode(@register_modes, :apply)

    @events << [:write_attempt, mode, expected_count]

    if mode == :raise_before_write
      raise IOError, "simulated I/O failure before write"
    end

    return [] unless row_matches?(id, expected_count, expected_run_at)

    if mode == :no_match
      return []
    end

    apply_failure(period, message, backtrace)
    @events << [:write_applied, @row[:error_count]]

    if mode == :apply_then_raise
      raise IOError, "simulated I/O failure after write"
    end

    [@row.dup]
  end

  def read_job_state(_params)
    @reads += 1
    mode = next_mode(@read_modes, :ok)
    @events << [:read_attempt, mode]

    case mode
    when :raise
      raise IOError, "simulated I/O failure while reading"
    when :missing
      return []
    when Proc
      mode.call(@row)
    end

    @row ? [@row.dup] : []
  end

  def row_matches?(id, expected_count, expected_run_at)
    @row &&
      @row[:id] == id &&
      @row[:error_count].to_i == expected_count.to_i &&
      Que::FailureRegistration.normalize_run_at(@row[:run_at]) ==
        Que::FailureRegistration.normalize_run_at(expected_run_at) &&
      @row[:finished_at].nil? &&
      @row[:expired_at].nil?
  end

  def apply_failure(period, message, backtrace)
    @mutations += 1
    @row[:error_count]          += 1
    @row[:run_at]               = @now + period.to_f
    @row[:last_error_message]   = message
    @row[:last_error_backtrace] = backtrace
  end
end

class FailureRegistrationSpecJob < Que::Job
  def run(*_args)
    raise 'original job failure'
  end
end

class FailureRegistrationSpec < Minitest::Spec
  def setup
    @previous_pool = Que.instance_variable_get(:@pool)
    @original_run_at = Time.now - 5
    @store = FailureRegistrationSpecStore.new(
      id:                    123,
      run_at:                @original_run_at,
      error_count:           0,
      last_error_message:    nil,
      last_error_backtrace:  nil,
      finished_at:           nil,
      expired_at:            nil,
    )
    Que.pool = @store
  end

  def teardown
    Que.pool = @previous_pool
  end

  def new_job
    FailureRegistrationSpecJob.new(
      id:          @store.row[:id],
      run_at:      @store.row[:run_at],
      error_count: @store.row[:error_count],
      args:        [],
      kwargs:      {},
      data:        {},
    )
  end

  def run_job
    job = new_job
    job._run(reraise_errors: false)
    job
  end

  def registration_for(job)
    job.que_failure_registration
  end

  it "registers a normal failure once and exposes its retry time and reason" do
    job = run_job
    registration = registration_for(job)

    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :applied, registration.status
    assert_equal "RuntimeError: original job failure", registration.last_error_message
    assert_in_delta @store.now + 4, registration.retry_at, 0.001
    assert_equal "original job failure", registration.error_message
    assert_equal registration.attempt, job.failure_attempt
    assert_equal registration.attempt_id, job.attempt_id
  end

  it "finds its own committed registration when the write response was lost" do
    @store.register_modes = [:apply_then_raise]
    job = run_job
    registration = registration_for(job)

    assert_equal 1, @store.write_attempts
    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :applied, registration.status
    assert_equal :existing_registration, registration.basis
    assert_in_delta @store.now + 4, registration.retry_at, 0.001
    assert_equal "RuntimeError: original job failure", registration.last_error_message
  end

  it "does not write a second time when the first response was lost and the fallback would fail" do
    @store.register_modes = [:apply_then_raise, :raise_before_write]
    job = run_job
    registration = registration_for(job)

    assert_equal 1, @store.write_attempts
    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :applied, registration.status
    assert_equal 1, registration.register_count
  end

  it "lets the fallback compensate only when the first write did not happen" do
    @store.register_modes = [:raise_before_write, :apply]
    job = run_job
    registration = registration_for(job)

    assert_equal 2, @store.write_attempts
    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :applied, registration.status
    assert_equal 2, registration.register_count
  end

  it "compensates when a conditional write matched no rows but the attempt was unchanged" do
    @store.register_modes = [:no_match, :apply]
    job = run_job
    registration = registration_for(job)

    assert_equal 2, @store.write_attempts
    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :applied, registration.status
  end

  it "does not increment when the compensating write also fails before writing" do
    @store.register_modes = [:raise_before_write, :raise_before_write]
    @store.read_modes = [:ok, :ok, :ok]

    job = run_job
    registration = registration_for(job)

    assert_equal 2, @store.write_attempts
    assert_equal 0, @store.mutations
    assert_equal 0, @store.row[:error_count]
    assert_equal :not_applied, registration.status
    assert_equal 2, registration.register_count
  end

  it "keeps an unknown state requeryable until the row can be read" do
    @store.register_modes = [:raise_before_write]
    @store.read_modes = [:raise, :raise]

    job = run_job
    registration = registration_for(job)

    assert_equal 1, @store.write_attempts
    assert_equal 0, @store.mutations
    assert_equal :unknown, registration.status
    assert_equal 2, registration.read_count

    @store.read_modes = [:ok]
    registration.requery

    assert_equal :not_applied, registration.status
    assert_equal 0, @store.row[:error_count]

    @store.register_modes = [:apply]
    registration.register

    assert_equal :applied, registration.status
    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
  end

  it "does not let an old attempt refresh a newer worker's schedule" do
    @store.row[:error_count] = 1
    @store.row[:run_at] = @store.now + 30
    @store.row[:last_error_message] = "OtherError: another worker failed"

    job = FailureRegistrationSpecJob.new(
      id:          123,
      run_at:      @original_run_at,
      error_count: 0,
      args:        [],
      kwargs:      {},
      data:        {},
    )
    job._run(reraise_errors: false)
    registration = registration_for(job)

    assert_equal 0, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_in_delta @store.now + 30, @store.row[:run_at], 0.001
    assert_equal :superseded, registration.status
    assert_equal :job_state_advanced, registration.basis
  end

  it "does not refresh a schedule changed after this attempt's registration" do
    @store.row[:error_count] = 1
    @store.row[:run_at] = @store.now + 100
    @store.row[:last_error_message] = "RuntimeError: original job failure"

    job = FailureRegistrationSpecJob.new(
      id:          123,
      run_at:      @original_run_at,
      error_count: 0,
      args:        [],
      kwargs:      {},
      data:        {},
    )
    job._run(reraise_errors: false)
    registration = registration_for(job)

    assert_equal 0, @store.mutations
    assert_equal 1, @store.write_attempts
    assert_equal 1, @store.row[:error_count]
    assert_in_delta @store.now + 100, @store.row[:run_at], 0.001
    assert_equal :applied, registration.status
    assert_in_delta @store.now + 100, registration.retry_at, 0.001
  end

  it "leaves an expired job alone while preserving the original error path" do
    @store.row[:error_count] = 1
    @store.row[:expired_at] = @store.now
    @store.row[:last_error_message] = "RuntimeError: original job failure"

    job = FailureRegistrationSpecJob.new(
      id:          123,
      run_at:      @original_run_at,
      error_count: 0,
      args:        [],
      kwargs:      {},
      data:        {},
    )
    job._run(reraise_errors: false)
    registration = registration_for(job)

    assert_equal 0, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :resolved_elsewhere, registration.status
    assert_equal :job_expired, registration.basis
    assert_instance_of RuntimeError, job.que_error
    assert_equal "original job failure", job.que_error.message
  end

  it "does not overwrite the original failure reason when storage I/O fails" do
    @store.register_modes = [:apply_then_raise]

    job = run_job

    assert_equal "RuntimeError: original job failure", @store.row[:last_error_message]
    refute_match(/simulated I\/O/, @store.row[:last_error_message])
    assert_instance_of RuntimeError, job.que_error
    assert_equal "original job failure", job.que_error.message
  end

  it "keeps the original job error when the error handler itself fails" do
    job_class = Class.new(Que::Job) do
      def run(*_args)
        raise 'original job failure'
      end

      def handle_error(_error)
        raise 'error handler failure'
      end
    end

    job = job_class.new(
      id:          @store.row[:id],
      run_at:      @store.row[:run_at],
      error_count: @store.row[:error_count],
      args:        [],
      kwargs:      {},
      data:        {},
    )

    @store.register_modes = [:raise_before_write]
    job._run(reraise_errors: false)
    registration = registration_for(job)

    assert_equal 0, @store.mutations
    assert_instance_of RuntimeError, job.que_error
    assert_equal "original job failure", job.que_error.message
    assert_equal :not_applied, registration.status
  end

  it "supports a manual retry with no error without clearing an existing contract" do
    job = FailureRegistrationSpecJob.new(
      id:          @store.row[:id],
      run_at:      @store.row[:run_at],
      error_count: @store.row[:error_count],
      args:        [],
      kwargs:      {},
      data:        {},
    )

    job.singleton_class.send(:define_method, :run) { retry_in(50) }

    job._run(reraise_errors: false)
    registration = registration_for(job)

    assert_equal 1, @store.mutations
    assert_equal 1, @store.row[:error_count]
    assert_equal :applied, registration.status
    assert_nil registration.last_error_message
    assert_in_delta @store.now + 50, registration.retry_at, 0.001
  end
end
