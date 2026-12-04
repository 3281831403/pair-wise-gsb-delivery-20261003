require 'resque/job/report'

module Resque
  # A Resque::Job represents a unit of work. Each job lives on a
  # single queue and has an associated payload object. The payload
  # is a hash with two attributes: `class` and `args`. The `class` is
  # the name of the Ruby class which should be used to run the
  # job. The `args` are an array of arguments which should be passed
  # to the Ruby class's `perform` class-level method.
  #
  # You can manually run a job using this code:
  #
  #   job = Resque::Job.reserve(:high)
  #   klass = Resque::Job.constantize(job.payload['class'])
  #   klass.perform(*job.payload['args'])
  class Job
    include Helpers
    extend Helpers
    def redis
      Resque.redis
    end
    alias :data_store :redis

    def self.redis
      Resque.redis
    end

    def self.data_store
      self.redis
    end

    # Given a Ruby object, returns a string suitable for storage in a
    # queue.
    def encode(object)
      Resque.encode(object)
    end

    # Given a string, returns a Ruby object.
    def decode(object)
      Resque.decode(object)
    end

    # Given a Ruby object, returns a string suitable for storage in a
    # queue.
    def self.encode(object)
      Resque.encode(object)
    end

    # Given a string, returns a Ruby object.
    def self.decode(object)
      Resque.decode(object)
    end

    # Given a word with dashes, returns a camel cased version of it.
    def classify(dashed_word)
      Resque.classify(dashed_word)
    end

    # Tries to find a constant with the name specified in the argument string
    def constantize(camel_cased_word)
      Resque.constantize(camel_cased_word)
    end

    # Raise Resque::Job::DontPerform from a before_perform hook to
    # abort the job.
    DontPerform = Class.new(StandardError)

    # The worker object which is currently processing this job.
    attr_accessor :worker

    # Optional reporter used by #perform. A reporter can also be supplied
    # directly to #perform_with_report.
    attr_accessor :reporter

    # The name of the queue from which this job was pulled (or is to be
    # placed)
    attr_reader :queue

    # This job's associated payload object.
    attr_reader :payload

    def initialize(queue, payload)
      @queue = queue
      @payload = payload
      @failure_hooks_ran = false
      @last_execution_report = nil
    end

    # Creates a job by placing it on a queue. Expects a string queue
    # name, a string class name, and an optional array of arguments to
    # pass to the class' `perform` method.
    #
    # Raises an exception if no queue or class is given.
    def self.create(queue, klass, *args)
      Resque.validate(klass, queue)

      if Resque.inline?
        # Instantiating a Resque::Job and calling perform on it so callbacks run
        # decode(encode(args)) to ensure that args are normalized in the same manner as a non-inline job
        new(:inline, {'class' => klass, 'args' => decode(encode(args))}).perform
      else
        Resque.push(queue, :class => klass.to_s, :args => args)
      end
    end

    # Removes a job from a queue. Expects a string queue name, a
    # string class name, and, optionally, args.
    #
    # Returns the number of jobs destroyed.
    #
    # If no args are provided, it will remove all jobs of the class
    # provided.
    #
    # That is, for these two jobs:
    #
    # { 'class' => 'UpdateGraph', 'args' => ['defunkt'] }
    # { 'class' => 'UpdateGraph', 'args' => ['mojombo'] }
    #
    # The following call will remove both:
    #
    #   Resque::Job.destroy(queue, 'UpdateGraph')
    #
    # Whereas specifying args will only remove the 2nd job:
    #
    #   Resque::Job.destroy(queue, 'UpdateGraph', 'mojombo')
    #
    # This method can be potentially very slow and memory intensive,
    # depending on the size of your queue, as it loads all jobs into
    # a Ruby array before processing.
    def self.destroy(queue, klass, *args)
      klass = klass.to_s
      destroyed = 0

      if args.empty?
        data_store.everything_in_queue(queue).each do |string|
          if decode(string)['class'] == klass
            destroyed += data_store.remove_from_queue(queue,string).to_i
          end
        end
      else
        destroyed += data_store.remove_from_queue(queue, encode(:class => klass, :args => args))
      end

      destroyed
    end

    # Given a string queue name, returns an instance of Resque::Job
    # if any jobs are available. If not, returns nil.
    def self.reserve(queue)
      return unless payload = Resque.pop(queue)
      new(queue, payload)
    end

    # Attempts to perform the work represented by this job instance.
    # Calls #perform on the class given in the payload with the
    # arguments given in the payload.
    def perform
      perform_with_report(@reporter).result
    end

    # Runs the job and returns an ExecutionReport describing every phase
    # which was actually entered. The legacy #perform entry point keeps
    # returning only true or false.
    def perform_with_report(reporter = nil, &block)
      if reporter.is_a?(Hash)
        reporter = reporter[:reporter] || reporter[:report]
      end
      reporter ||= @reporter
      reporter ||= Resque.job_reporter if Resque.respond_to?(:job_reporter)
      report = ExecutionReport.new(self, reporter)
      @last_execution_report = report
      result = nil
      canceled = false
      escaped_error = nil
      always_error = nil

      report.start

      begin
        job = payload_class
        job_args = args || []

        report.enter_phase(:before_perform)
        begin
          before_hooks.each do |hook|
            begin
              report.enter_hook(:before_perform, hook)
              job.send(hook, *job_args)
            rescue DontPerform
              report.cancel_hook(:before_perform, hook)
              report.skip_phase(:around_perform, :perform, :after_perform)
              result = false
              canceled = true
              break
            rescue Exception => e
              report.fail_hook(:before_perform, hook, e)
              report.note_failure_origin(:before_perform, hook, e)
              report.skip_phase(:around_perform, :perform, :after_perform)
              raise
            else
              report.complete_hook(:before_perform, hook)
            end
          end
        ensure
          if report.phase(:before_perform).entered? &&
             !report.phase(:before_perform).failed? &&
             !report.phase(:before_perform).canceled?
            report.complete_phase(:before_perform)
          end
        end

        unless canceled
          # Execute the job. Do it in an around_perform hook if available.
          if around_hooks.empty?
            run_body(job, job_args, report)
          else
            report.enter_phase(:around_perform)
            run_around_hooks(job, job_args, report, 0)
            if report.phase(:around_perform).status == :entered
              report.complete_phase(:around_perform)
            end
          end

          report.enter_phase(:after_perform)
          begin
            after_hooks.each do |hook|
              begin
                report.enter_hook(:after_perform, hook)
                job.send(hook, *job_args)
              rescue Exception => e
                report.fail_hook(:after_perform, hook, e)
                report.note_failure_origin(:after_perform, hook, e, :only_if_unset => true)
                raise
              else
                report.complete_hook(:after_perform, hook)
              end
            end
          ensure
            if report.phase(:after_perform).entered? && !report.phase(:after_perform).failed?
              report.complete_phase(:after_perform)
            end
          end
        end

        result = report.performed?
        report
      rescue Exception => e
        escaped_error = e
        report.skip_phase(:after_perform) unless report.phase(:after_perform).entered?
        report.note_failure_origin(:job, nil, e, :only_if_unset => true)
        begin
          run_failure_hooks(e, report)
        rescue Exception => failure_error
          escaped_error = failure_error
          report.note_failure_origin(:on_failure, nil, failure_error, :only_if_unset => true)
          raise
        end
        raise
      ensure
        begin
          run_always_hooks(escaped_error, report)
        rescue Exception => e
          always_error = e
          report.note_failure_origin(:always, nil, e, :only_if_unset => true)
          raise
        ensure
          report.finish(result, escaped_error || always_error)
          report.notify_finished
          block.call(report) if block
        end
      end
    end

    # The report produced by the most recent #perform or #perform_with_report.
    def execution_report
      @last_execution_report
    end
    alias last_execution_report execution_report
    alias last_report execution_report
    alias perform_report execution_report
    alias report execution_report
    alias execution execution_report
    alias attempt execution_report

    def status
      execution_report
    end

    def perform_with_status(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    def perform_with_execution_report(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    def perform_and_report(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    def perform_with_result(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    def perform_with_execution(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    def perform_with_details(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    def perform_with_outcome(reporter = nil, &block)
      perform_with_report(reporter, &block)
    end

    # Returns the actual class constant represented in this job's payload.
    def payload_class
      @payload_class ||= constantize(@payload['class'])
    end

    # Returns the payload class as a string without raising NameError
    def payload_class_name
      payload_class.to_s
    rescue NameError
      'No Name'
    end

    def has_payload_class?
      payload_class != Object
    rescue NameError
      false
    end

    # Returns an array of args represented in this job's payload.
    def args
      @payload['args']
    end

    # Given an exception object, hands off the needed parameters to
    # the Failure module.
    def fail(exception)
      begin
        run_failure_hooks(exception)
      rescue Exception => e
        raise e
      ensure
        Failure.create \
          :payload   => payload,
          :exception => exception,
          :worker    => worker,
          :queue     => queue
      end
    end

    # Creates an identical job, essentially placing this job back on
    # the queue.
    def recreate
      self.class.create(queue, payload_class, *args)
    end

    # String representation
    def inspect
      obj = @payload
      "(Job{%s} | %s | %s)" % [ @queue, obj['class'], obj['args'].inspect ]
    end

    # Equality
    def ==(other)
      queue == other.queue &&
        payload_class == other.payload_class &&
        args == other.args
    end

    def before_hooks
      @before_hooks ||= Plugin.before_hooks(payload_class)
    end

    def around_hooks
      @around_hooks ||= Plugin.around_hooks(payload_class)
    end

    def after_hooks
      @after_hooks ||= Plugin.after_hooks(payload_class)
    end

    def failure_hooks
      @failure_hooks ||= Plugin.failure_hooks(payload_class)
    end

    def always_hooks
      @always_hooks ||= Plugin.always_hooks(payload_class)
    end

    def run_failure_hooks(exception, report = nil)
      begin
        job_args = args || []
        if has_payload_class?
          unless @failure_hooks_ran
            report.enter_phase(:on_failure) if report
            failure_hooks.each do |hook|
              begin
                report.enter_hook(:on_failure, hook) if report
                payload_class.send(hook, exception, *job_args)
              rescue Exception => e
                report.fail_hook(:on_failure, hook, e) if report
                raise
              else
                report.complete_hook(:on_failure, hook) if report
              end
            end
            report.complete_phase(:on_failure) if report
          end
        elsif report
          report.skip_phase(:on_failure)
        end
      rescue Exception => e
        error_message = "Additional error (#{e.class}: #{e}) occurred in running failure hooks for job #{inspect}\n" \
                        "Original error that caused job failure was #{e.class}: #{exception.class}: #{exception.message}"
        raise RuntimeError.new(error_message)
      ensure
        @failure_hooks_ran = true
      end
    end

    def run_always_hooks(job_failure = nil, report = nil)
      job_args = args || []
      if has_payload_class?
        report.enter_phase(:always) if report
        always_hooks.each do |hook|
          begin
            report.enter_hook(:always, hook) if report
            payload_class.send(hook, *job_args)
          rescue Exception => e
            report.fail_hook(:always, hook, e) if report
            raise
          else
            report.complete_hook(:always, hook) if report
          end
        end
        report.complete_phase(:always) if report
      elsif report
        report.skip_phase(:always)
      end
    rescue Exception => e
      if job_failure
        error_message = "Additional error (#{e.class}: #{e}) occurred in running always hooks for job #{inspect}\n" \
          "Original error that caused job failure was #{e.class}: #{job_failure.class}: #{job_failure.message}"
        raise RuntimeError.new(error_message)
      end
      raise e
    end

    private

    def run_body(job, job_args, report)
      report.enter_phase(:perform)
      begin
        value = job.perform(*job_args)
      rescue Exception => e
        report.fail_phase(:perform, e)
        report.note_failure_origin(:perform, nil, e)
        raise
      else
        report.complete_phase(:perform, value)
        value
      end
    end

    def run_around_hooks(job, job_args, report, index)
      hooks = around_hooks
      return run_body(job, job_args, report) if index >= hooks.length

      hook = hooks[index]
      yielded = false

      begin
        report.enter_hook(:around_perform, hook)
        value = job.send(hook, *job_args) do
          yielded = true
          report.mark_hook_yielded(:around_perform, hook)
          run_around_hooks(job, job_args, report, index + 1)
        end
      rescue Exception => e
        report.fail_hook(:around_perform, hook, e, :yielded => yielded)
        report.note_failure_origin(:around_perform, hook, e, :only_if_unset => true)
        unless yielded
          report.skip_phase(:perform, :after_perform)
          skip_remaining_around_hooks(report, hooks, index + 1)
        end
        raise
      else
        if yielded
          report.complete_hook(:around_perform, hook, value, :yielded => true)
        else
          report.short_circuit_hook(:around_perform, hook)
          report.skip_phase(:perform)
          skip_remaining_around_hooks(report, hooks, index + 1)
        end
        value
      end
    end

    def skip_remaining_around_hooks(report, hooks, index)
      hooks[index..-1].to_a.each do |hook|
        report.skip_hook(:around_perform, hook)
      end
    end
  end
end
