module Capistrano
  # Tracks the execution state of `before`/`after` hooks for a single
  # deploy ("release") attempt.
  #
  # Rake only invokes a task once per process, which is exactly right for
  # one attempt: every stage (phase) of the attempt shares a single run of
  # each hook. When a new attempt is started (e.g. a release is retried
  # against new artifacts in the same process), the registered hooks --
  # and only the hooks -- are re-enabled so they run again, without
  # reloading the Capfile or resetting the invocation state of unrelated
  # tasks.
  #
  #   Capistrano::DeployAttempt.restart!           # begin a new attempt
  #   Capistrano::DeployAttempt.current.succeeded  # hooks completed in it
  #   Capistrano::DeployAttempt.current.incomplete # hooks still pending
  #   Capistrano::DeployAttempt.attempts           # finished attempts
  #
  class DeployAttempt
    # Raised when a hook (indirectly) triggers itself within one attempt.
    class CircularHookError < StandardError; end

    Registration = Struct.new(:name, :scope, :tracked)

    @registrations = []
    @attempts = []
    @current = nil
    @sequence = 0

    class << self
      attr_reader :registrations, :attempts

      # Registers a hook task. Hooks registered via `after` are `tracked`
      # and have their outcome recorded per attempt; every registered hook
      # is re-enabled when a new attempt starts.
      def register(name, scope, tracked:)
        registration = Registration.new(name.to_s, scope, tracked)
        registrations << registration unless registrations.include?(registration)
      end

      # The attempt currently in progress.
      def current
        @current ||= new(next_sequence)
      end

      # Archives the current attempt and starts a fresh one, re-enabling
      # all registered hook tasks so they run again for the new attempt.
      # The invocation state of any other task is left untouched.
      def restart!
        attempts << current
        @current = new(next_sequence)
        registered_tasks.each(&:reenable)
        @current
      end

      # Clears all registration and attempt state. Intended for tests.
      def reset!
        @registrations = []
        @attempts = []
        @current = nil
        @sequence = 0
      end

      # All registered hook tasks that are currently defined.
      def registered_tasks
        registrations.map { |registration| lookup(registration) }.compact.uniq
      end

      # Full names of registered hooks whose outcome is tracked per attempt.
      def tracked_hook_names
        registrations.select(&:tracked).map do |registration|
          task = lookup(registration)
          task.name if task
        end.compact.uniq
      end

      private

      def lookup(registration)
        Rake.application.lookup(registration.name, registration.scope)
      end

      def next_sequence
        @sequence += 1
      end
    end

    attr_reader :id, :succeeded, :failed

    def initialize(id)
      @id = id
      @succeeded = []
      @failed = []
      @running = []
    end

    # Runs a tracked hook, recording its outcome for this attempt. Rake's
    # own once-only semantics decide whether the hook task actually
    # executes, so multiple stages of one attempt share a single run.
    def run_hook(name)
      name = name.to_s

      guard_reentry!(name)
      @running.push(name)
      begin
        yield
        @failed.delete(name)
        succeeded << name unless succeeded.include?(name)
      rescue StandardError
        failed << name unless failed.include?(name)
        raise
      ensure
        @running.delete(name)
      end
    end

    # Raises CircularHookError if the given hook is re-entered while it is
    # still running in this attempt.
    def guard_reentry!(name)
      name = name.to_s
      return unless running?(name)

      raise CircularHookError,
            "Circular hook detected in deploy attempt #{id}: " \
            "#{(@running + [name]).join(' => ')}"
    end

    def running?(name)
      @running.include?(name.to_s)
    end

    # Tracked hooks that have not completed successfully in this attempt.
    def incomplete
      self.class.tracked_hook_names - succeeded
    end
  end
end
