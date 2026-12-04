require 'minitest/autorun'
$LOAD_PATH.unshift File.expand_path('../lib', __dir__)
require 'resque'

module ExecutionReportAcceptance
  class RecordingReporter < Resque::Job::Reporter
    attr_reader :finished_reports

    def initialize
      super
      @finished_reports = []
    end

    def finished(report)
      @finished_reports << report
    end

    def hook_short_circuited(report, phase, hook)
      report(report)
    end

    def hook_canceled(report, phase, hook)
      report(report)
    end
  end

  class BeforeCancelJob
    class << self
      attr_accessor :events
    end

    def self.before_perform_stop
      events << :before_perform
      raise Resque::Job::DontPerform
    end

    def self.perform
      events << :perform
    end

    def self.after_perform_trace
      events << :after_perform
    end

    def self.always_trace
      events << :always
    end
  end

  class AroundSkipJob
    class << self
      attr_accessor :events
    end

    def self.around_perform_a_outer
      events << :around_outer
      yield
      events << :around_outer_finished
    end

    def self.around_perform_b_gate
      events << :around_gate
      false
    end

    def self.around_perform_c_inner
      events << :around_inner
      yield
    end

    def self.perform
      events << :perform
    end

    def self.after_perform_trace
      events << :after_perform
    end

    def self.always_trace
      events << :always
    end
  end

  class AroundFailureJob
    def self.around_perform_stop
      raise RuntimeError, 'around stopped'
    end

    def self.perform
      raise 'perform should not run'
    end

    def self.always_trace
      nil
    end
  end

  class AroundBodyFailureJob
    class << self
      attr_accessor :events
    end

    def self.around_perform_wrap
      events << :around_start
      begin
        yield
      ensure
        events << :around_ensure
      end
    end

    def self.perform
      events << :perform
      raise RuntimeError, 'body inside around stopped'
    end

    def self.always_trace
      events << :always
    end
  end

  class AlwaysFailureJob
    class << self
      attr_accessor :events
    end

    def self.perform
      events << :perform
    end

    def self.after_perform_trace
      events << :after_perform
    end

    def self.always_stop
      events << :always
      raise RuntimeError, 'always stopped'
    end
  end

  class BeforeFailureJob
    class << self
      attr_accessor :events
    end

    def self.before_perform_stop
      events << :before_perform
      raise RuntimeError, 'before stopped'
    end

    def self.perform
      events << :perform
    end

    def self.always_trace
      events << :always
    end
  end

  class AroundSkipAfterFailureJob
    class << self
      attr_accessor :events
    end

    def self.around_perform_gate
      events << :around_gate
      false
    end

    def self.perform
      events << :perform
    end

    def self.after_perform_stop
      events << :after_perform
      raise RuntimeError, 'after stopped after around skip'
    end

    def self.always_trace
      events << :always
    end
  end

  class AfterFailureJob
    class << self
      attr_accessor :events
    end

    def self.perform
      events << :perform
    end

    def self.after_perform_stop
      events << :after_perform
      raise RuntimeError, 'after stopped'
    end

    def self.always_trace
      events << :always
    end
  end

  class BodyFailureJob
    class << self
      attr_accessor :events
    end

    def self.perform
      events << :perform
      raise RuntimeError, 'body stopped'
    end

    def self.after_perform_trace
      events << :after_perform
    end

    def self.on_failure_trace(*_args)
      events << :on_failure
    end

    def self.always_trace
      events << :always
    end
  end

  class SuccessfulJob
    class << self
      attr_accessor :events
    end

    def self.perform
      events << :perform
      :done
    end

    def self.after_perform_trace
      events << :after_perform
    end

    def self.always_trace
      events << :always
    end
  end

  def self.job(klass)
    Resque::Job.new('test', 'class' => klass.name, 'args' => [])
  end

  def job(klass)
    ExecutionReportAcceptance.job(klass)
  end
end

describe 'Resque::Job execution reports' do
  include ExecutionReportAcceptance

  it 'reports a before hook cancellation without pretending the body ran' do
    ExecutionReportAcceptance::BeforeCancelJob.events = []
    report = job(ExecutionReportAcceptance::BeforeCancelJob).perform_with_report

    assert_equal false, report.result
    assert_equal false, report.performed?
    assert_equal false, report.body_entered?
    assert_equal :canceled, report.decision
    assert_equal :before_perform, report.deciding_phase
    assert_equal 'before_perform_stop', report.decision_hook
    assert_equal [:before_perform, :always], ExecutionReportAcceptance::BeforeCancelJob.events
    assert_includes report.skipped_phases, :perform
    assert_includes report.skipped_phases, :after_perform
    assert_equal :completed, report.finalization_status
    assert_equal false, report.summary.perform_failure?
  end

  it 'reports an around short circuit separately and keeps real after/always work' do
    ExecutionReportAcceptance::AroundSkipJob.events = []
    report = job(ExecutionReportAcceptance::AroundSkipJob).perform_with_report

    assert_equal false, report.result
    assert_equal false, report.performed?
    assert_equal false, report.body_entered?
    assert_equal :short_circuited, report.decision
    assert_equal :around_perform, report.deciding_phase
    assert_equal 'around_perform_b_gate', report.decision_hook
    assert_equal [:around_outer, :around_gate, :around_outer_finished, :after_perform, :always], ExecutionReportAcceptance::AroundSkipJob.events
    assert_equal :completed, report.phase(:after_perform).status
    assert_includes report.skipped_phases, :perform
    assert_includes report.skipped_hooks.map { |entry| entry[:hook] }, 'around_perform_c_inner'
    assert_equal false, report.summary.perform_failure?
    assert_equal false, report.summary.failed?
  end

  it 'still proves the body ran when a post-perform hook is the failing phase' do
    ExecutionReportAcceptance::AfterFailureJob.events = []
    job_instance = job(ExecutionReportAcceptance::AfterFailureJob)
    error = assert_raises(RuntimeError) do
      job_instance.perform_with_report
    end

    report = job_instance.execution_report
    assert_equal 'after stopped', error.message
    assert_equal true, report.body_entered?
    assert_equal true, report.body_completed?
    assert_equal true, report.performed?
    assert_equal :failed, report.decision
    assert_equal :after_perform, report.deciding_phase
    assert_equal 'after_perform_stop', report.decision_hook
    assert_equal false, report.perform_failure?
    assert_equal [:perform, :after_perform, :always], ExecutionReportAcceptance::AfterFailureJob.events
    assert_equal :completed, report.finalization_status
  end

  it 'explains a body exception with the same phase vocabulary' do
    ExecutionReportAcceptance::BodyFailureJob.events = []
    job_instance = job(ExecutionReportAcceptance::BodyFailureJob)
    assert_raises(RuntimeError) do
      job_instance.perform_with_report
    end

    report = job_instance.execution_report
    assert_equal true, report.body_entered?
    assert_equal false, report.body_completed?
    assert_equal :failed, report.decision
    assert_equal :perform, report.deciding_phase
    assert_equal true, report.perform_failure?
    assert_equal [:perform, :on_failure, :always], ExecutionReportAcceptance::BodyFailureJob.events
    assert_equal :completed, report.finalization_status
    assert_kind_of RuntimeError, report.exception
  end

  it 'names the failing around hook rather than making callers infer it' do
    job_instance = job(ExecutionReportAcceptance::AroundFailureJob)
    assert_raises(RuntimeError) do
      job_instance.perform_with_report
    end

    report = job_instance.execution_report
    assert_equal false, report.body_entered?
    assert_equal :failed, report.decision
    assert_equal :around_perform, report.deciding_phase
    assert_equal 'around_perform_stop', report.decision_hook
    assert_includes report.skipped_phases, :perform
    assert_equal :completed, report.finalization_status
  end

  it 'distinguishes a body failure from an around wrapper failure' do
    ExecutionReportAcceptance::AroundBodyFailureJob.events = []
    job_instance = job(ExecutionReportAcceptance::AroundBodyFailureJob)
    assert_raises(RuntimeError) { job_instance.perform_with_report }

    report = job_instance.execution_report
    assert_equal true, report.body_entered?
    assert_equal false, report.body_completed?
    assert_equal :failed, report.decision
    assert_equal :perform, report.deciding_phase
    assert_equal true, report.perform_failure?
    assert_equal [:completed, :failed, :failed].sort, [
      report.phase(:before_perform).status,
      report.phase(:around_perform).status,
      report.phase(:perform).status
    ].sort
    assert_equal [:around_start, :perform, :around_ensure, :always],
      ExecutionReportAcceptance::AroundBodyFailureJob.events
  end

  it 'reports a before hook failure without entering the body' do
    ExecutionReportAcceptance::BeforeFailureJob.events = []
    job_instance = job(ExecutionReportAcceptance::BeforeFailureJob)
    assert_raises(RuntimeError) { job_instance.perform_with_report }

    report = job_instance.execution_report
    assert_equal false, report.body_entered?
    assert_equal :failed, report.decision
    assert_equal :before_perform, report.deciding_phase
    assert_equal 'before_perform_stop', report.decision_hook
    assert_equal false, report.perform_failure?
    assert_equal [:before_perform, :always], ExecutionReportAcceptance::BeforeFailureJob.events
  end

  it 'keeps the body execution marker when only the always hook fails' do
    ExecutionReportAcceptance::AlwaysFailureJob.events = []
    job_instance = job(ExecutionReportAcceptance::AlwaysFailureJob)
    error = assert_raises(RuntimeError) { job_instance.perform_with_report }

    report = job_instance.execution_report
    assert_equal 'always stopped', error.message
    assert_equal true, report.body_completed?
    assert_equal true, report.performed?
    assert_equal :failed, report.decision
    assert_equal :always, report.deciding_phase
    assert_equal false, report.perform_failure?
    assert_equal :failed, report.finalization_status
    assert_equal [:perform, :after_perform, :always], ExecutionReportAcceptance::AlwaysFailureJob.events
  end

  it 'lets a later after hook failure own the final decision after an around skip' do
    ExecutionReportAcceptance::AroundSkipAfterFailureJob.events = []
    job_instance = job(ExecutionReportAcceptance::AroundSkipAfterFailureJob)
    error = assert_raises(RuntimeError) { job_instance.perform_with_report }

    report = job_instance.execution_report
    assert_equal 'after stopped after around skip', error.message
    assert_equal false, report.body_entered?
    assert_equal :failed, report.decision
    assert_equal :after_perform, report.deciding_phase
    assert_equal 'after_perform_stop', report.decision_hook
    assert_equal false, report.perform_failure?
    assert_equal [:around_gate, :after_perform, :always],
      ExecutionReportAcceptance::AroundSkipAfterFailureJob.events
  end

  it 'keeps the legacy perform return values' do
    ExecutionReportAcceptance::BeforeCancelJob.events = []
    assert_equal false, job(ExecutionReportAcceptance::BeforeCancelJob).perform

    ExecutionReportAcceptance::AroundSkipJob.events = []
    assert_equal false, job(ExecutionReportAcceptance::AroundSkipJob).perform

    ExecutionReportAcceptance::SuccessfulJob.events = []
    assert_equal true, job(ExecutionReportAcceptance::SuccessfulJob).perform
  end

  it 'delivers a finished report to a reporter and through a worker stand-in' do
    reporter = ExecutionReportAcceptance::RecordingReporter.new
    ExecutionReportAcceptance::SuccessfulJob.events = []
    report = job(ExecutionReportAcceptance::SuccessfulJob).perform_with_report(reporter)

    assert_equal :performed, report.decision
    assert_equal :perform, report.deciding_phase
    assert_equal [report], reporter.finished_reports

    worker = Resque::Worker.new(:test)
    worker.fork_per_job = false
    worker.job_reporter = reporter
    worker.perform(job(ExecutionReportAcceptance::SuccessfulJob))
    assert_instance_of Resque::Job::ExecutionReport, worker.last_job_report
  end

  it 'exposes cancellation and around-skip reports from the worker stand-in' do
    worker = Resque::Worker.new(:test)
    worker.fork_per_job = false

    ExecutionReportAcceptance::BeforeCancelJob.events = []
    worker.perform(job(ExecutionReportAcceptance::BeforeCancelJob))
    assert_equal :canceled, worker.last_job_report.decision
    assert_equal false, worker.last_job_report.perform_failure?

    ExecutionReportAcceptance::AroundSkipJob.events = []
    worker.perform(job(ExecutionReportAcceptance::AroundSkipJob))
    assert_equal :short_circuited, worker.last_job_report.decision
    assert_equal false, worker.last_job_report.perform_failure?
  end

  it 'does not count a before cancel or around skip as a body failure in a summary' do
    ExecutionReportAcceptance::BeforeCancelJob.events = []
    before_report = job(ExecutionReportAcceptance::BeforeCancelJob).perform_with_report
    ExecutionReportAcceptance::AroundSkipJob.events = []
    around_report = job(ExecutionReportAcceptance::AroundSkipJob).perform_with_report

    summary = Resque::Job::ExecutionSummary.combine([before_report, around_report])
    assert_equal 2, summary.total
    assert_equal 0, summary.performed
    assert_equal 1, summary.canceled
    assert_equal 1, summary.short_circuited
    assert_equal 0, summary.perform_failures
    assert_equal false, summary.perform_failure?
    assert_equal false, summary.failure?
  end
end
