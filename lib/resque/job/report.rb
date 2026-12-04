module Resque
  class Job
    # A record of one hook invocation during a job attempt.
    class HookEntry
      attr_reader :phase, :hook
      attr_accessor :status, :value, :exception
      attr_accessor :yielded

      def initialize(phase, hook)
        @phase = phase
        @hook = hook.to_s
        @status = :entered
        @exception = nil
        @value = nil
        @yielded = false
      end

      def entered?
        @status != :skipped
      end

      def completed?
        @status == :completed
      end

      def failed?
        @status == :failed
      end

      def canceled?
        @status == :canceled
      end

      def short_circuited?
        @status == :short_circuited
      end

      def skipped?
        @status == :skipped
      end

      def yielded?
        @yielded
      end

      def to_h
        {
          :phase => @phase,
          :hook => @hook,
          :status => @status,
          :entered => entered?,
          :completed => completed?,
          :failed => failed?,
          :canceled => canceled?,
          :short_circuited => short_circuited?,
          :skipped => skipped?,
          :yielded => yielded?,
          :exception => @exception,
          :value => @value
        }
      end
    end

    # The state of a lifecycle phase and the hooks which were reached in it.
    class PhaseEntry
      attr_reader :name, :hooks, :skipped_hooks
      attr_accessor :status

      def initialize(name)
        @name = name
        @status = :skipped
        @hooks = []
        @skipped_hooks = []
      end

      def entered?
        @status != :skipped
      end

      def completed?
        @status == :completed
      end

      def failed?
        @status == :failed
      end

      def canceled?
        @status == :canceled
      end

      def short_circuited?
        @status == :short_circuited
      end

      def skipped?
        @status == :skipped
      end

      def to_h
        {
          :phase => @name,
          :status => @status,
          :entered => entered?,
          :completed => completed?,
          :failed => failed?,
          :canceled => canceled?,
          :short_circuited => short_circuited?,
          :skipped => skipped?,
          :hooks => @hooks.map(&:to_h),
          :skipped_hooks => @skipped_hooks.map(&:to_s)
        }
      end
    end

    # A compact, hash-like view of what happened to one job attempt.
    class ExecutionSummary
      KEYS = [
        :performed, :body_entered, :body_completed, :canceled,
        :short_circuited, :failed, :perform_failure, :finalized,
        :decision, :deciding_phase, :decision_hook, :classification,
        :executed, :job_failed, :failure, :actual_execution
      ].freeze
      BOOLEAN_KEYS = [
        :performed, :body_entered, :body_completed, :canceled,
        :short_circuited, :failed, :perform_failure, :finalized,
        :executed, :job_failed, :failure, :actual_execution
      ].freeze

      def initialize(report)
        @report = report
        @values = {
          :performed => report.performed?,
          :body_entered => report.body_entered?,
          :body_completed => report.body_completed?,
          :canceled => report.canceled?,
          :short_circuited => report.short_circuited?,
          :skipped => report.short_circuited? || report.canceled?,
          :failed => report.failed?,
          :job_failed => report.failed?,
          :failure => report.failed?,
          :perform_failure => report.perform_failure?,
          :body_failure => report.perform_failure?,
          :executed => report.body_entered?,
          :actual_execution => report.body_entered?,
          :finalized => report.finalized?,
          :decision => report.decision,
          :deciding_phase => report.deciding_phase,
          :decision_hook => report.decision_hook,
          :classification => report.classification
        }
      end

      def [](key)
        @values[key.to_sym]
      end

      def fetch(key, *args, &block)
        @values.fetch(key.to_sym, *args, &block)
      end

      def key?(key)
        @values.key?(key.to_sym)
      end

      def to_h
        @values.dup
      end

      KEYS.each { |key| define_method(key) { @values[key] } }
      BOOLEAN_KEYS.each { |key| define_method("#{key}?") { !!@values[key] } }

      alias body_failure? perform_failure?
      def success?; performed?; end
      def skipped; @values[:skipped]; end
      def skipped?; !!@values[:skipped]; end

      def self.combine(reports)
        AggregateExecutionSummary.new(reports)
      end

      class << self
        alias aggregate combine
        alias summarize combine
      end
    end

    # Aggregate view for callers which inspect a batch of attempts.
    class AggregateExecutionSummary
      attr_reader :reports, :total, :performed, :body_entered, :body_completed
      attr_reader :canceled, :short_circuited, :failed, :perform_failures, :finalized

      def initialize(reports)
        @reports = Array(reports)
        @total = @reports.length
        @performed = count { |report| report.performed? }
        @body_entered = count { |report| report.body_entered? }
        @body_completed = count { |report| report.body_completed? }
        @canceled = count { |report| report.canceled? }
        @short_circuited = count { |report| report.short_circuited? }
        @failed = count { |report| report.failed? }
        @perform_failures = count { |report| report.perform_failure? }
        @finalized = count { |report| report.finalized? }
      end

      def perform_failure?
        @perform_failures > 0
      end
      alias body_failure? perform_failure?

      def failure?
        @failed > 0
      end

      def success?
        @perform_failures.zero? && @failed.zero?
      end

      def [](key)
        to_h[key.to_sym]
      end

      def to_h
        {
          :total => @total,
          :performed => @performed,
          :body_entered => @body_entered,
          :body_completed => @body_completed,
          :canceled => @canceled,
          :short_circuited => @short_circuited,
          :failed => @failed,
          :perform_failures => @perform_failures,
          :perform_failure => perform_failure?,
          :body_failure => perform_failure?,
          :finalized => @finalized,
          :decisions => @reports.map { |report| report.decision }
        }
      end

      private

      def count
        @reports.count { |report| yield report }
      end
    end

    # The detailed result of one job attempt.
    #
    # This is produced by Job#perform_with_report (and stored on the job as
    # Job#execution_report). Job#perform itself continues to return the old
    # true/false value.
    class ExecutionReport
      PHASES = [
        :before_perform,
        :around_perform,
        :perform,
        :after_perform,
        :on_failure,
        :always
      ].freeze

      attr_reader :job, :reporter, :result, :exception
      attr_reader :started_at, :finished_at
      attr_reader :deciding_phase, :decision_hook, :decision
      attr_reader :failure_phase, :failure_hook

      def self.summarize(reports)
        ExecutionSummary.combine(reports)
      end

      class << self
        alias aggregate summarize
        alias combine summarize
        alias summary_for summarize
      end

      def initialize(job = nil, reporter = nil)
        @job = job
        @reporter = reporter
        @started = false
        @finished = false
        @started_at = nil
        @finished_at = nil
        @result = nil
        @exception = nil
        @termination = nil
        @failure_origin = nil
        @body_entered = false
        @body_completed = false
        @phase_entries = {}
        PHASES.each { |phase| @phase_entries[phase] = PhaseEntry.new(phase) }
        @events = []
        @entered_path = []
        @skipped_path = []
      end

      def start
        return if @started
        @started = true
        @started_at = Time.now
        notify(:started, self)
      end

      def started?
        @started
      end

      def finish(result = nil, exception = nil)
        return if @finished
        @result = result
        @exception ||= exception
        @finished = true
        @finished_at = Time.now
        PHASES.each { |phase| skip_phase(phase) unless phase_entry(phase).entered? }
        @decision = resolve_decision
        @deciding_phase, @decision_hook = resolve_decider
        notify(:decision, self)
        self
      end

      def finished?
        @finished
      end

      def phase(name)
        phase_entry(name)
      end
      alias stage phase

      def phase_status(phase)
        phase_entry(phase).status
      end
      alias status_for_phase phase_status
      alias status_of phase_status

      def state(phase = nil)
        phase.nil? ? outcome : phase_entry(phase)
      end

      def entered?(phase)
        phase_entry(phase).entered?
      end

      def phase_skipped?(phase)
        phase_entry(phase).skipped?
      end

      def phase_failed?(phase)
        phase_entry(phase).failed?
      end

      def entered_hook?(phase, hook)
        entry = hook_entry(phase, hook)
        !!(entry && entry.entered?)
      end

      def phase_statuses
        PHASES.each_with_object({}) do |phase, result|
          result[phase] = phase_entry(phase).status
        end
      end
      alias phases phase_statuses
      alias statuses phase_statuses
      alias state_statuses phase_statuses
      alias stage_statuses phase_statuses

      def phase_details
        PHASES.each_with_object({}) do |phase, result|
          result[phase] = phase_entry(phase).to_h
        end
      end

      def entered_phases
        @entered_path.map { |entry| entry[:phase] }.uniq
      end
      alias visited_phases entered_phases
      alias phases_entered entered_phases
      alias executed_phases entered_phases
      alias entered entered_phases
      alias visited entered_phases

      def skipped_phases
        @skipped_path.reject { |phase| phase == :on_failure }
      end
      alias unexecuted_phases skipped_phases
      alias skipped_phases_path skipped_phases
      alias not_executed_phases skipped_phases
      alias skipped skipped_phases

      def all_skipped_phases
        @skipped_path.dup
      end

      def skipped_hooks
        PHASES.each_with_object([]) do |phase, result|
          phase_entry(phase).skipped_hooks.each do |hook|
            result << {:phase => phase, :hook => hook.to_s}
          end
        end
      end
      alias unexecuted_hooks skipped_hooks

      def entered_hooks
        PHASES.each_with_object([]) do |phase, result|
          phase_entry(phase).hooks.each do |hook|
            result << {:phase => phase, :hook => hook.hook, :status => hook.status}
          end
        end
      end

      def entered_path
        @entered_path.map(&:dup)
      end
      alias path entered_path
      alias visited_path entered_path

      def events
        @events.map(&:dup)
      end
      alias event_log events

      def skipped_path
        skipped_phases
      end

      def body_entered?
        @body_entered
      end
      alias body_ran? body_entered?
      alias executed? body_entered?
      alias ran? body_entered?
      alias body_performed? body_entered?

      def body_completed?
        @body_completed
      end
      alias completed? body_completed?

      def performed?
        body_completed?
      end
      alias job_was_performed? performed?
      def performed; performed?; end
      def body_entered; body_entered?; end
      def body_completed; body_completed?; end

      def success?
        performed? && !failed? && !canceled? && !short_circuited?
      end

      def canceled?
        @termination && @termination[:decision] == :canceled
      end
      alias cancelled? canceled?
      def canceled; canceled?; end
      alias cancelled canceled?

      def short_circuited?
        @termination && @termination[:decision] == :short_circuited
      end
      def short_circuited; short_circuited?; end

      def skipped?(phase = nil)
        return short_circuited? if phase.nil?
        phase_entry(phase).skipped?
      end

      def failed?
        @failure_origin != nil
      end
      def failed; failed?; end

      def perform_failure?
        !!(body_entered? && !body_completed?)
      end
      alias body_failure? perform_failure?
      alias perform_failed? perform_failure?
      def perform_failure; perform_failure?; end

      def failure_origin
        @failure_origin && @failure_origin.dup
      end

      def body_failure_origin?
        @failure_origin && @failure_origin[:phase] == :perform
      end

      def finalized?
        phase_entry(:always).completed?
      end

      def finalization_status
        phase_entry(:always).status
      end
      alias finalization finalization_status

      def always_ran?
        phase_entry(:always).entered?
      end
      alias finalized_with_always? always_ran?

      def after_performed?
        phase_entry(:after_perform).entered?
      end
      alias after_ran? after_performed?
      alias after_perform? after_performed?

      def on_failure_performed?
        phase_entry(:on_failure).entered?
      end
      alias on_failure_ran? on_failure_performed?

      def before_performed?
        phase_entry(:before_perform).entered?
      end
      alias before_ran? before_performed?

      def around_performed?
        phase_entry(:around_perform).entered?
      end
      alias around_ran? around_performed?

      def always?
        always_ran?
      end

      def enter_phase(phase)
        entry = phase_entry(phase)
        entry.status = :entered if entry.skipped?
        @body_entered = true if phase == :perform
        record_entered(:phase, phase, nil)
        notify(:phase_entered, self, phase)
        entry
      end

      def complete_phase(phase, value = nil)
        entry = phase_entry(phase)
        entry.status = :completed if entry.entered? && !entry.failed? && !entry.canceled? && !entry.short_circuited?
        @body_completed = true if phase == :perform && entry.completed?
        record_event(:phase_completed, phase, nil, :status => entry.status, :value => value)
        notify(:phase_completed, self, phase, value)
        entry
      end

      def fail_phase(phase, exception)
        entry = phase_entry(phase)
        entry.status = :failed
        record_event(:phase_failed, phase, nil, :exception => exception)
        notify(:phase_failed, self, phase, exception)
        entry
      end

      def skip_phase(*phases)
        phases.flatten.each do |phase|
          entry = phase_entry(phase)
          next if entry.entered?
          entry.status = :skipped
          record_skipped(phase, nil, :phase)
          notify(:phase_skipped, self, phase)
        end
      end

      def enter_hook(phase, hook)
        enter_phase(phase) unless phase_entry(phase).entered?
        entry = HookEntry.new(phase, hook)
        phase_entry(phase).hooks << entry
        record_entered(:hook, phase, entry.hook)
        notify(:hook_entered, self, phase, entry.hook)
        entry
      end

      def mark_hook_yielded(phase, hook)
        hook_entry(phase, hook).yielded = true
      end

      def complete_hook(phase, hook, value = nil, yielded: nil)
        entry = hook_entry(phase, hook)
        entry.value = value
        entry.status = :completed if entry.entered? && !entry.failed?
        entry.yielded = yielded unless yielded.nil?
        record_event(:hook_completed, phase, entry.hook, :status => entry.status, :value => value)
        notify(:hook_completed, self, phase, entry.hook, value)
        entry
      end

      def fail_hook(phase, hook, exception, yielded: nil)
        entry = hook_entry(phase, hook)
        entry.status = :failed
        entry.exception = exception
        entry.yielded = yielded unless yielded.nil?
        phase_entry(phase).status = :failed if phase_entry(phase).entered?
        record_event(:hook_failed, phase, entry.hook, :exception => exception)
        notify(:hook_failed, self, phase, entry.hook, exception)
        entry
      end

      def cancel_hook(phase, hook)
        entry = hook_entry(phase, hook)
        entry.status = :canceled
        phase_entry(phase).status = :canceled
        record_event(:hook_canceled, phase, entry.hook)
        note_termination(phase, entry.hook, :canceled)
        notify(:hook_canceled, self, phase, entry.hook)
        entry
      end

      def short_circuit_hook(phase, hook)
        entry = hook_entry(phase, hook)
        entry.status = :short_circuited
        phase_entry(phase).status = :short_circuited
        record_event(:hook_short_circuited, phase, entry.hook)
        note_termination(phase, entry.hook, :short_circuited)
        notify(:hook_short_circuited, self, phase, entry.hook)
        entry
      end

      def skip_hook(phase, hook)
        phase_entry(phase).skipped_hooks << hook.to_s
        record_skipped(phase, hook, :hook)
        notify(:hook_skipped, self, phase, hook.to_s)
      end

      def note_termination(phase, hook, decision)
        @termination ||= {
          :phase => phase,
          :hook => hook && hook.to_s,
          :decision => decision
        }
        @deciding_phase ||= phase
        @decision_hook ||= hook && hook.to_s
        @decision ||= decision
      end

      def note_failure_origin(phase, hook = nil, exception = nil, only_if_unset: false)
        return if only_if_unset && @failure_origin
        @failure_origin = {
          :phase => phase,
          :hook => hook && hook.to_s,
          :exception => exception
        }
        @exception ||= exception
        @failure_phase = phase
        @failure_hook = hook && hook.to_s
        @deciding_phase = phase
        @decision_hook = hook && hook.to_s
        @decision = :failed
      end

      def body_failure_origin
        @failure_origin if body_failure_origin?
      end

      def summary
        ExecutionSummary.new(self)
      end

      def reporter_name
        @reporter && @reporter.class.name
      end

      def to_h
        {
          :outcome => decision || decision_for_state,
          :status => decision || decision_for_state,
          :classification => classification,
          :result => @result,
          :performed => performed?,
          :body_entered => body_entered?,
          :body_completed => body_completed?,
          :canceled => canceled?,
          :cancelled => canceled?,
          :short_circuited => short_circuited?,
          :skipped => skipped?,
          :failed => failed?,
          :perform_failure => perform_failure?,
          :body_failure => perform_failure?,
          :decision => decision || decision_for_state,
          :deciding_phase => deciding_phase,
          :decision_phase => deciding_phase,
          :decided_by => deciding_phase,
          :decision_hook => decision_hook,
          :decision_hook_symbol => decision_hook_symbol,
          :decided_by_hook => decision_hook_symbol,
          :failure_phase => failure_phase,
          :failure_hook => failure_hook,
          :entered_phases => entered_phases,
          :entered => entered_phases,
          :skipped_phases => skipped_phases,
          :unexecuted => skipped_phases,
          :all_skipped_phases => all_skipped_phases,
          :entered_path => entered_path,
          :skipped_path => skipped_path,
          :events => events,
          :entered_hooks => entered_hooks,
          :skipped_hooks => skipped_hooks,
          :phases => phase_statuses,
          :phase_details => phase_details,
          :finalization => finalization_status,
          :finalization_status => finalization_status,
          :finalized => finalized?,
          :always_ran => always_ran?,
          :exception => @exception,
          :summary => summary.to_h
        }
      end

      def [](key)
        to_h[key.to_sym]
      end

      def inspect
        "#<%s outcome=%s performed=%p decision=%s hook=%p entered=%s skipped=%s>" % [
          self.class, outcome, performed?, decision, decision_hook,
          entered_phases.inspect, skipped_phases.inspect
        ]
      end

      def decision_hook_symbol
        @decision_hook && @decision_hook.to_sym
      end
      alias decision_hook_sym decision_hook_symbol

      def deciding_hook
        decision_hook_symbol
      end

      def decision_phase
        @deciding_phase
      end
      alias decided_by deciding_phase
      alias decision_stage deciding_phase

      def decided_by_hook
        decision_hook_symbol
      end

      def outcome
        @decision || decision_for_state
      end
      alias status outcome

      def classification
        return :perform_failure if perform_failure?
        return :failed if failed?
        return :before_cancel if canceled?
        return :around_skip if short_circuited?
        return :performed if performed?
        :unknown
      end
      alias category classification

      def notify(event, *args)
        return unless @reporter
        callback = @reporter
        if callback.respond_to?(event)
          callback.public_send(event, *args)
        elsif callback.respond_to?(:event)
          callback.event(event, *args)
        elsif event == :finished
          if callback.respond_to?(:report)
            callback.report(self)
          elsif callback.respond_to?(:record)
            callback.record(self)
          elsif callback.respond_to?(:call)
            callback.call(self)
          end
        end
      rescue StandardError => error
        @reporter_error ||= error
      end

      def reporter_error
        @reporter_error
      end

      def notify_finished
        notify(:finished, self)
      end

      private

      def phase_entry(phase)
        @phase_entries[phase] ||= PhaseEntry.new(phase)
      end

      def hook_entry(phase, hook)
        phase_entry(phase).hooks.reverse.find { |entry| entry.hook == hook.to_s }
      end

      def record_entered(kind, phase, hook)
        event = {:type => kind, :phase => phase, :hook => hook, :status => :entered}
        @events << event
        @entered_path << event
      end

      def record_event(type, phase, hook, details = {})
        @events << {:type => type, :phase => phase, :hook => hook, :status => :event}.merge(details)
      end

      def record_skipped(phase, hook, kind)
        event = {:type => :skipped, :kind => kind, :phase => phase, :hook => hook}
        @events << event
        @skipped_path << phase unless @skipped_path.include?(phase)
      end

      def resolve_decision
        return :failed if @failure_origin
        return @termination[:decision] if @termination
        return :performed if body_completed?
        :short_circuited
      end

      def resolve_decider
        if @failure_origin
          [@failure_origin[:phase], @failure_origin[:hook]]
        elsif @termination
          [@termination[:phase], @termination[:hook]]
        elsif body_completed?
          [:perform, nil]
        else
          [:around_perform, nil]
        end
      end

      def decision_for_state
        return :failed if failed?
        return :canceled if canceled?
        return :short_circuited if short_circuited?
        return :performed if performed?
        :pending
      end
    end

    # Optional observer for ExecutionReport events.
    #
    # Subclasses can override any of the callbacks. A reporter passed to
    # Job#perform_with_report may also implement #event(event_name, *args).
    class Reporter
      attr_reader :reports

      def initialize
        @reports = []
      end

      def report(report)
        @reports << report
      end

      def call(report)
        report(report)
      end

      def started(report); end
      def phase_entered(report, phase); end
      def phase_completed(report, phase, value); end
      def phase_failed(report, phase, exception); end
      def phase_skipped(report, phase); end
      def hook_entered(report, phase, hook); end
      def hook_completed(report, phase, hook, value); end
      def hook_failed(report, phase, hook, exception); end
      def hook_canceled(report, phase, hook); end
      def hook_short_circuited(report, phase, hook); end
      def hook_skipped(report, phase, hook); end
      def decision(report); end
      def finished(report)
        report(report)
      end
    end

    ExecutionReporter = Reporter
    Report = ExecutionReport
    Status = ExecutionReport
    RunReport = ExecutionReport
    Execution = ExecutionReport
    Attempt = ExecutionReport
    AggregateSummary = AggregateExecutionSummary
    BatchSummary = AggregateExecutionSummary
  end
end
