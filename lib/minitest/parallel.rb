require "thread"

module Minitest
  module Parallel # :nodoc:

    ##
    # The engine used to run multiple tests in parallel.

    class Executor

      ##
      # The size of the pool of workers.

      attr_reader :size

      ##
      # Create a parallel test executor of with +size+ workers.
      #
      # When +fail_fast+ is true, the first recorded failure stops the
      # executor: jobs still waiting in the queue are not started, but
      # are recorded as skipped so they still show up in the report.
      # Jobs already running always finish (including teardown) and
      # record their real result.

      def initialize size, fail_fast: false
        @size      = size
        @fail_fast = fail_fast
        @queue     = Thread::Queue.new
        @pool      = nil
        @lock      = Mutex.new
        @trigger   = nil
      end

      ##
      # Is this executor stopping at the first recorded failure?

      attr_reader :fail_fast
      alias fail_fast? fail_fast

      ##
      # Has the executor been stopped by a failure? Reset by #start, so
      # the next run never inherits a previous run's stop.

      def stopped?
        @lock.synchronize { !!@trigger }
      end

      ##
      # Start the executor

      def start
        @lock.synchronize { @trigger = nil }

        @pool  = Array.new(size) {
          Thread.new @queue do |queue|
            Thread.current.abort_on_exception = true
            while job = queue.pop do
              klass, method, reporter = job
              reporter.synchronize { reporter.prerecord klass, method }
              result = stopped? ? skip_result(klass, method) : klass.new(method).run
              reporter.synchronize { reporter.record result }
              stop! result if fail_fast? && result.failure && !result.skipped?
            end
          end
        }
      end

      ##
      # Add a job to the queue

      def << work; @queue << work; end

      ##
      # Shuts down the pool of workers by signalling them to quit and
      # waiting for them all to finish what they're currently working
      # on.

      def shutdown
        size.times { @queue << nil }
        @pool.each(&:join)
      end

      private

      def stop! result # :nodoc:
        @lock.synchronize { @trigger ||= result }
      end

      def skip_result klass, method # :nodoc:
        trigger = @lock.synchronize { @trigger }

        runnable = klass.new method
        runnable.failures << Minitest::Skip.new(
          "fail-fast: not started after #{trigger.class_name}##{trigger.name} failed")
        runnable.time = 0.0

        Minitest::Result.from runnable
      end
    end

    module Test # :nodoc:
      def _synchronize; Minitest::Test.io_lock.synchronize { yield }; end # :nodoc:

      module ClassMethods # :nodoc:
        def run klass, method_name, reporter
          Minitest.parallel_executor << [klass, method_name, reporter]
        end

        def run_order
          :parallel
        end
      end
    end
  end
end
