#!/usr/bin/env ruby
# frozen_string_literal: true

# Callback-order probe for delayed_job.
#
# Scenario
#   * job starts with attempts = 0
#   * the payload#perform method raises on every call
#   * payload#max_attempts returns 2
#   * payload defines a custom reschedule_at(time, attempts)
#   * one worker drains the queue:
#       run 1 -> payload error -> custom reschedule_at -> job requeued
#       run 2 -> payload error -> attempts reaches 2 -> permanent failure
#
# The probe records the worker lifecycle hooks (:perform, :error, :failure),
# the payload hooks (before/perform/error/after/failure/reschedule_at) and the
# value of `attempts` / `run_at` / `failed_at` seen at each point.
#
# Run: ruby probes/callback_order_probe.rb

require 'logger'

ROOT = File.expand_path('..', __dir__)
$LOAD_PATH.unshift File.join(ROOT, 'lib')
$LOAD_PATH.unshift File.join(ROOT, 'spec')

require 'delayed_job'
require 'delayed/backend/test'

# ---------------------------------------------------------------------------
# Event recorder
# ---------------------------------------------------------------------------
module Probe
  class << self
    attr_accessor :current_job
    attr_reader :events, :t0
  end

  def self.reset!
    @events = []
    @current_job = nil
    @t0 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
  end
  reset!

  def self.record(source, name, **fields)
    event = {
      seq: @events.size + 1,
      at: Time.now,
      elapsed: Process.clock_gettime(Process::CLOCK_MONOTONIC) - @t0,
      source: source,
      name: name,
      fields: fields
    }
    @events << event
    event
  end

  def self.stamp(time)
    time ? time.strftime('%H:%M:%S.%6N') : 'nil'
  end

  def self.stamp_full(time)
    time ? time.strftime('%Y-%m-%d %H:%M:%S.%6N %z') : 'nil'
  end

  def self.head(text, limit = 46)
    return 'nil' if text.nil?

    line = text.to_s.lines.first.to_s.strip
    line.length > limit ? "#{line[0, limit]}..." : line
  end

  def self.describe(error)
    raised = error.respond_to?(:raised_at) ? error.raised_at : nil
    "#{error.class}: #{error.message} (object_id=#{error.object_id}, raised_at=#{stamp_full(raised)})"
  end
end

# ---------------------------------------------------------------------------
# Payload under observation
# ---------------------------------------------------------------------------
class CallbackOrderProbeJob
  class Boom < StandardError
    attr_reader :run, :raised_at

    def initialize(run, raised_at)
      @run = run
      @raised_at = raised_at
      super("probe boom ##{run}")
    end
  end

  class << self
    attr_accessor :perform_count
  end
  self.perform_count = 0

  # Payload-level knob: two attempts are allowed in total.
  def max_attempts
    2
  end

  def perform
    self.class.perform_count += 1
    error = Boom.new(self.class.perform_count, Time.now)
    Probe.record(
      :payload, :perform_raise,
      attempts: Probe.current_job&.attempts,
      exception_class: error.class.name,
      exception_object_id: error.object_id,
      exception_message: error.message,
      raised_at: Probe.stamp_full(error.raised_at)
    )
    raise error
  end

  # Called by Delayed::Backend::Base#invoke_job before the worker sees the error.
  def before(job)
    Probe.current_job = job
    Probe.record(
      :payload, :before,
      attempts: job.attempts,
      run_at: Probe.stamp(job.run_at),
      last_error: Probe.head(job.last_error),
      iv_error: job.error ? job.error.message : 'nil'
    )
  end

  # Called from invoke_job's rescue block, before Worker#reschedule runs.
  def error(job, exception)
    Probe.record(
      :payload, :error,
      attempts: job.attempts,
      exception: Probe.describe(exception),
      iv_error: job.error ? "#{job.error.class}: #{job.error.message}" : 'nil',
      last_error: Probe.head(job.last_error),
      failed_at: Probe.stamp(job.failed_at)
    )
  end

  # Called from invoke_job's ensure block, after #error.
  def after(job)
    Probe.record(:payload, :after, attempts: job.attempts, run_at: Probe.stamp(job.run_at))
  end

  # Custom back-off. Delayed::Backend::Base#reschedule_at is called by
  # Worker#reschedule with (db_time_now, attempts) AFTER attempts was bumped.
  # Returning the argument time makes the retry immediately available.
  def reschedule_at(time, attempts)
    Probe.record(
      :payload, :reschedule_at,
      attempts: attempts,
      time_arg: Probe.stamp(time),
      now: Probe.stamp(Time.now)
    )
    time
  end

  # Called from Worker#failed, only when attempts reached max_attempts.
  def failure(job)
    Probe.record(
      :payload, :failure,
      attempts: job.attempts,
      run_at: Probe.stamp(job.run_at),
      failed_at: Probe.stamp(job.failed_at),
      last_error: Probe.head(job.last_error),
      iv_error: job.error ? "#{job.error.class}: #{job.error.message}" : 'nil'
    )
  end
end

# ---------------------------------------------------------------------------
# Wire up the test backend and the worker lifecycle
# ---------------------------------------------------------------------------
Delayed::Worker.logger = Logger.new(File::NULL)
Delayed::Worker.backend = :test
# Default is true: the job row is destroyed on permanent failure, so failed_at
# is never persisted. Set KEEP_FAILED=1 to exercise the fail! branch instead.
keep_failed = ENV['KEEP_FAILED'] == '1'
Delayed::Worker.destroy_failed_jobs = !keep_failed
Delayed::Backend::Test::Job.delete_all

worker = Delayed::Worker.new
lifecycle = Delayed::Worker.lifecycle

lifecycle.before(:perform) do |_worker, job|
  Probe.current_job = job
  Probe.record(
    :lifecycle, :perform_before,
    attempts: job.attempts,
    job_id: job.id,
    run_at: Probe.stamp(job.run_at),
    failed_at: Probe.stamp(job.failed_at)
  )
end

lifecycle.after(:perform) do |_worker, job|
  Probe.record(
    :lifecycle, :perform_after,
    attempts: job.attempts,
    job_id: job.id,
    run_at: Probe.stamp(job.run_at),
    failed_at: Probe.stamp(job.failed_at),
    queue_count: Delayed::Job.count
  )
end

lifecycle.before(:error) do |_worker, job|
  Probe.record(
    :lifecycle, :error_before,
    attempts: job.attempts,
    iv_error: job.error ? "#{job.error.class}: #{job.error.message}" : 'nil',
    last_error: Probe.head(job.last_error),
    run_at: Probe.stamp(job.run_at)
  )
end

lifecycle.after(:error) do |_worker, job|
  Probe.record(
    :lifecycle, :error_after,
    attempts: job.attempts,
    iv_error: job.error ? "#{job.error.class}: #{job.error.message}" : 'nil',
    last_error: Probe.head(job.last_error),
    run_at: Probe.stamp(job.run_at),
    failed_at: Probe.stamp(job.failed_at)
  )
end

lifecycle.before(:failure) do |_worker, job|
  Probe.record(
    :lifecycle, :failure_before,
    attempts: job.attempts,
    run_at: Probe.stamp(job.run_at),
    failed_at: Probe.stamp(job.failed_at),
    last_error: Probe.head(job.last_error)
  )
end

lifecycle.after(:failure) do |_worker, job|
  Probe.record(
    :lifecycle, :failure_after,
    attempts: job.attempts,
    run_at: Probe.stamp(job.run_at),
    failed_at: Probe.stamp(job.failed_at),
    queue_count: Delayed::Job.count
  )
end

job = Delayed::Job.enqueue(CallbackOrderProbeJob.new)
Probe.record(
  :probe, :enqueued,
  job_id: job.id,
  attempts: job.attempts,
  run_at: Probe.stamp(job.run_at),
  queue_count: Delayed::Job.count
)

result = worker.work_off(10)
Probe.record(
  :probe, :work_off_result,
  successes: result[0],
  failures: result[1],
  queue_count: Delayed::Job.count
)

# ---------------------------------------------------------------------------
# Rendering helpers
# ---------------------------------------------------------------------------
attempt_no = 0
Probe.events.each do |event|
  attempt_no += 1 if event[:source] == :lifecycle && event[:name] == :perform_before
  event[:attempt] = attempt_no.zero? ? nil : attempt_no
end

def detail_for(event)
  f = event[:fields]
  case [event[:source], event[:name]]
  when [:probe, :enqueued]
    "job_id=#{f[:job_id]} run_at=#{f[:run_at]} attempts=#{f[:attempts]} queue=#{f[:queue_count]}"
  when [:probe, :work_off_result]
    "successes=#{f[:successes]} failures=#{f[:failures]} queue=#{f[:queue_count]}"
  when [:lifecycle, :perform_before]
    "job_id=#{f[:job_id]} run_at=#{f[:run_at]} failed_at=#{f[:failed_at]}"
  when [:lifecycle, :perform_after]
    "run_at=#{f[:run_at]} failed_at=#{f[:failed_at]} queue=#{f[:queue_count]}"
  when [:lifecycle, :error_before]
    "iv_error=#{f[:iv_error]} last_error=#{f[:last_error]}"
  when [:lifecycle, :error_after]
    "run_at=#{f[:run_at]} failed_at=#{f[:failed_at]} last_error=#{f[:last_error]}"
  when [:lifecycle, :failure_before]
    "run_at=#{f[:run_at]} failed_at=#{f[:failed_at]} last_error=#{f[:last_error]}"
  when [:lifecycle, :failure_after]
    "run_at=#{f[:run_at]} failed_at=#{f[:failed_at]} queue=#{f[:queue_count]}"
  when [:payload, :before]
    "run_at=#{f[:run_at]} last_error=#{f[:last_error]} iv_error=#{f[:iv_error]}"
  when [:payload, :perform_raise]
    "exception=#{f[:exception_class]} #{f[:exception_message]} (object_id=#{f[:exception_object_id]}, raised_at=#{f[:raised_at]})"
  when [:payload, :error]
    "exception=#{f[:exception]} | iv_error=#{f[:iv_error]} | last_error=#{f[:last_error]} | failed_at=#{f[:failed_at]}"
  when [:payload, :after]
    "run_at=#{f[:run_at]}"
  when [:payload, :reschedule_at]
    "arg(time=#{f[:time_arg]}, attempts=#{f[:attempts]}) at now=#{f[:now]} -> returns time (immediate retry)"
  when [:payload, :failure]
    "run_at=#{f[:run_at]} failed_at=#{f[:failed_at]} last_error=#{f[:last_error]} iv_error=#{f[:iv_error]}"
  else
    f.map { |key, value| "#{key}=#{value}" }.join(' ')
  end
end

def event_in(section, source, name)
  section[:events].find { |event| event[:source] == source && event[:name] == name }
end

def attempts_of(section, source, name)
  event = event_in(section, source, name)
  event && event[:fields][:attempts]
end

puts 'Delayed Job callback-order probe'
puts "backend=test  payload=CallbackOrderProbeJob  max_attempts=2  initial attempts=0  custom reschedule_at=immediate"
puts
printf("%-3s %-7s %10s  %-9s %-15s %-8s %s\n", 'seq', 'attempt', 'elapsed', 'source', 'event', 'attempts', 'detail')
puts '-' * 190
Probe.events.each do |event|
  printf(
    "%-3d %-7s %10s  %-9s %-15s %-8s %s\n",
    event[:seq],
    event[:attempt] || '-',
    format('+%.3fs', event[:elapsed]),
    event[:source],
    event[:name],
    event[:fields][:attempts].nil? ? '-' : event[:fields][:attempts],
    detail_for(event)
  )
end
puts

sections = []
Probe.events.each do |event|
  sections << { number: sections.size + 1, events: [] } if event[:source] == :lifecycle && event[:name] == :perform_before
  sections.last[:events] << event if sections.any?
end

puts 'Attempts observed at each observation point'
printf("  %-34s %-18s %s\n", 'observation point', 'attempt #1', 'attempt #2')
puts '  ' + '-' * 75
observation_rows = [
  ['payload before', :payload, :before],
  ['perform (raises)', :payload, :perform_raise],
  ['payload error', :payload, :error],
  ['lifecycle :error before', :lifecycle, :error_before],
  ['payload reschedule_at (arg)', :payload, :reschedule_at],
  ['lifecycle :error after', :lifecycle, :error_after],
  ['lifecycle :failure before', :lifecycle, :failure_before],
  ['payload failure', :payload, :failure],
  ['lifecycle :failure after', :lifecycle, :failure_after],
  ['lifecycle perform after', :lifecycle, :perform_after]
]
observation_rows.each do |label, source, name|
  values = sections.map do |section|
    value = attempts_of(section, source, name)
    if value.nil?
      name == :reschedule_at && section[:number] > 1 ? 'not called' : '-'
    else
      value.to_s
    end
  end
  printf("  %-34s %-18s %s\n", label, values[0], values[1])
end
puts

sections.each do |section|
  raise_event = event_in(section, :payload, :perform_raise)
  error_event = event_in(section, :payload, :error)
  reschedule_event = event_in(section, :payload, :reschedule_at)
  failure_event = event_in(section, :payload, :failure)
  error_after = event_in(section, :lifecycle, :error_after)
  before_event = event_in(section, :lifecycle, :perform_before)
  terminal = section[:events].last

  puts "Attempt ##{section[:number]} (job id=#{before_event[:fields][:job_id]})"
  puts "  started_at            #{Probe.stamp_full(section[:events].first[:at])}"
  puts "  run_at when reserved  #{before_event[:fields][:run_at]}"
  puts "  attempts when reserved #{before_event[:fields][:attempts]}"
  puts "  exception             #{raise_event[:fields][:exception_class]}: #{raise_event[:fields][:exception_message]} (raised_at=#{raise_event[:fields][:raised_at]})"
  if error_event
    puts "  payload#error sees    attempts=#{error_event[:fields][:attempts]}, failed_at=#{error_event[:fields][:failed_at]}, iv_error=#{error_event[:fields][:iv_error]}"
  end
  if reschedule_event
    puts "  reschedule_at         called with (time=#{reschedule_event[:fields][:time_arg]}, attempts=#{reschedule_event[:fields][:attempts]})"
    puts "  run_at after hook     #{error_after[:fields][:run_at]} (attempts=#{error_after[:fields][:attempts]}, failed_at=#{error_after[:fields][:failed_at]})"
    puts '  terminal              still queued for a retry'
  else
    puts '  reschedule_at         NOT CALLED (attempts would become 2, which is not < max_attempts=2)'
    puts "  payload#failure sees  attempts=#{failure_event[:fields][:attempts]}, failed_at=#{failure_event[:fields][:failed_at]}, iv_error=#{failure_event[:fields][:iv_error]}"
    puts "  run_at                unchanged at #{failure_event[:fields][:run_at]} (no new run time was scheduled)"
    terminal_state = keep_failed ? "kept, failed_at=#{Probe.stamp(job.failed_at)}" : 'destroyed'
    puts "  terminal              #{terminal_state}, queue_count=#{terminal[:fields][:queue_count]}"
  end
  puts
end

# ---------------------------------------------------------------------------
# Terminal summary
# ---------------------------------------------------------------------------
last_attempt = sections.last
last_raise = event_in(last_attempt, :payload, :perform_raise)
last_before = event_in(last_attempt, :lifecycle, :perform_before)
last_error_hook = event_in(last_attempt, :payload, :error)
last_failure_hook = event_in(last_attempt, :payload, :failure)
last_failure_after = event_in(last_attempt, :lifecycle, :failure_after)

puts 'Second run, recorded separately (the terminal failure)'
puts "  attempts at reserve   #{last_before[:fields][:attempts]} -> this run is attempt 2 of max_attempts=2"
puts "  started_at            #{Probe.stamp_full(last_before[:at])}"
puts "  exception class       #{last_raise[:fields][:exception_class]}"
puts "  exception object_id   #{last_raise[:fields][:exception_object_id]}"
puts "  exception message     #{last_raise[:fields][:exception_message]}"
puts "  raised_at             #{last_raise[:fields][:raised_at]}"
puts "  recorded_at (event)   #{Probe.stamp_full(last_raise[:at])}"
puts "  prior exception kept  #{last_error_hook[:fields][:iv_error]} (job.error while payload#error ran)"
puts "  failure hook ran_at   #{Probe.stamp_full(last_failure_hook[:at])}"
puts "  terminal state        #{keep_failed ? 'kept with failed_at set (fail!)' : 'removed from queue (destroy)'} for destroy_failed_jobs=#{Delayed::Worker.destroy_failed_jobs}"
puts "  failed_at during hook #{last_failure_hook[:fields][:failed_at]} (#{keep_failed ? 'fail! sets it after the hook returns' : 'destroy skips fail!, so it stays nil'})"
puts "  failed_at afterwards  #{Probe.stamp_full(job.failed_at)}"
puts "  rescheduled?          NO - run_at was not changed, no new run time was produced"
puts

# ---------------------------------------------------------------------------
# Assertions: fail loudly if the observed order does not match delayed_job's
# documented control flow.
# ---------------------------------------------------------------------------
checks = []
check = lambda do |label, &block|
  checks << [label, !!block.call]
end

first, second = sections
error_attempts = sections.map { |section| attempts_of(section, :payload, :error) }
reschedule_attempts = sections.map { |section| attempts_of(section, :payload, :reschedule_at) }
failure_attempts = sections.map { |section| attempts_of(section, :payload, :failure) }

check.call('perform raised twice') { CallbackOrderProbeJob.perform_count == 2 }
check.call('payload#error saw attempts 0 then 1') { error_attempts == [0, 1] }
check.call('custom reschedule_at called once, with attempts=1') { reschedule_attempts.compact == [1] }
check.call('second failure did NOT call reschedule_at') { reschedule_attempts[1].nil? }
check.call('payload#failure saw attempts=2') { failure_attempts.compact == [2] }
check.call('payload#failure saw failed_at=nil (fail!/destroy happens afterwards)') do
  event_in(second, :payload, :failure)[:fields][:failed_at] == 'nil'
end

check.call('order #1: error < reschedule_at < error(after)') do
  e = event_in(first, :payload, :error)[:seq]
  r = event_in(first, :payload, :reschedule_at)[:seq]
  a = event_in(first, :lifecycle, :error_after)[:seq]
  e < r && r < a
end
check.call('order #2: error < failure before < failure hook < failure after') do
  e = event_in(second, :payload, :error)[:seq]
  fb = event_in(second, :lifecycle, :failure_before)[:seq]
  pf = event_in(second, :payload, :failure)[:seq]
  fa = event_in(second, :lifecycle, :failure_after)[:seq]
  e < fb && fb < pf && pf < fa
end
check.call('first failure moved run_at forward') do
  before = event_in(first, :lifecycle, :perform_before)[:fields][:run_at]
  after = event_in(first, :lifecycle, :error_after)[:fields][:run_at]
  before != after
end
check.call('second failure left run_at untouched') do
  before = event_in(second, :lifecycle, :perform_before)[:fields][:run_at]
  after = event_in(second, :lifecycle, :error_after)[:fields][:run_at]
  before == after
end
check.call('job is gone from the queue after permanent failure') do
  keep_failed ? (Delayed::Job.count == 1 && job.failed?) : (Delayed::Job.count.zero? && !Delayed::Job.all.include?(job))
end
check.call('failed_at reflects destroy_failed_jobs') do
  keep_failed ? !job.failed_at.nil? : job.failed_at.nil?
end
check.call('permanent failure did not schedule the job to run again') do
  # run_at is exactly the value written by the last retry: nothing new was
  # scheduled, and the job cannot be picked up as available work.
  unchanged = event_in(second, :lifecycle, :perform_before)[:fields][:run_at] ==
              event_in(second, :lifecycle, :error_after)[:fields][:run_at]
  unchanged && (keep_failed ? Delayed::Job.find_available('probe', 5, 4.hours).empty? : true)
end
check.call('the two exceptions are distinct objects with distinct messages') do
  first_exception = event_in(first, :payload, :perform_raise)
  second_exception = event_in(second, :payload, :perform_raise)
  first_exception[:fields][:exception_object_id] != second_exception[:fields][:exception_object_id] &&
    first_exception[:fields][:exception_message] != second_exception[:fields][:exception_message]
end
check.call('payload#error receives the current exception, not the stored one') do
  first_arg = event_in(first, :payload, :error)[:fields][:exception]
  second_arg = event_in(second, :payload, :error)[:fields][:exception]
  stored = event_in(second, :payload, :error)[:fields][:iv_error]
  first_arg.include?('probe boom #1') && second_arg.include?('probe boom #2') && stored.include?('probe boom #1')
end

puts 'Assertions'
checks.each do |label, ok|
  puts "  #{ok ? 'PASS' : 'FAIL'}  #{label}"
end

exit(checks.all? { |_label, ok| ok } ? 0 : 1)
