# frozen_string_literal: true

# Infrastructure for bulk enqueueing jobs, including support for explicitly
# nested scopes.
#
# A scope collects the jobs scheduled inside its block without touching the
# database. Only the outermost (root) scope actually persists anything, and it
# does so only when its block completes without error. A nested scope has to
# opt in to having its jobs participate in the parent's commit; jobs from a
# scope whose block raises, or that did not opt in, are never persisted and
# never interfere with the jobs the outer scope keeps collecting.

module Que
  module BulkEnqueue
    # The key used to keep the stack of open scopes for the current thread.
    THREAD_LOCAL_KEY = :que_bulk_enqueue_scopes

    @entry_mutex = Mutex.new
    @entry_counter = 0

    class << self
      def next_entry_sequence
        @entry_mutex.synchronize { @entry_counter += 1 }
      end
    end

    def self.recorder
      Recorder.new
    end

    # Raised out of a nested scope when its block fails. The original error is
    # available via #cause, and the detached scope via #bulk_enqueue_scope.
    class NestedBulkEnqueueFailed < Error
      attr_reader :bulk_enqueue_scope

      def initialize(scope)
        @bulk_enqueue_scope = scope
        super("Nested .bulk_enqueue scope #{scope.identifier} failed: #{scope.error.class}: #{scope.error.message}")
      end
    end

    # One batch of jobs sharing a job class and job_options, and therefore
    # qualifying for a single bulk insert / one round of transaction work.
    class WriteRequest
      attr_reader :scope, :job_class, :job_options, :notify, :entries, :first_sequence

      def initialize(scope:, job_class:, job_options:, notify:, entries:, first_sequence:)
        @scope = scope
        @job_class = job_class
        @job_options = Que.recursively_freeze(job_options.dup)
        @notify = notify
        @entries = entries
        @first_sequence = first_sequence
      end

      def args_and_kwargs_array
        entries.map { |entry| entry.slice(:args, :kwargs) }
      end

      def synchronous?
        target_class.resolve_que_setting(:run_synchronously) && job_options[:run_at].nil?
      end

      def target_class
        job_options[:job_class] ? Que::Job : Que.constantize(job_class)
      end
    end

    # The default persistence collaborator: writes each request through the
    # existing bulk insert path. The insert path opens its own transaction for
    # every request that actually hits the database (synchronous jobs run in
    # memory instead).
    class Persister
      def persist(write_request)
        insert(write_request)
      end

      private

      def insert(write_request)
        write_request.target_class._bulk_enqueue_insert(
          write_request.args_and_kwargs_array,
          job_options: write_request.job_options,
          notify: write_request.notify,
        )
      end
    end

    # A persistence collaborator that never touches the database. It records
    # the write requests a root scope was eligible to make and the transaction
    # rounds that would have opened, returning stand-in job instances so the
    # full plan can be inspected without a database.
    class Recorder < Persister
      attr_reader :write_requests, :transaction_rounds

      def initialize
        @write_requests = []
        @transaction_rounds = []
      end

      def persist(write_request)
        @write_requests << write_request

        if write_request.synchronous?
          # Mirror the real path: synchronous jobs run in memory, in order,
          # without a database transaction.
          return insert(write_request)
        end

        # Only the non-synchronous path is eligible to open a transaction.
        @transaction_rounds << {
          scope: write_request.scope,
          job_class: write_request.job_class,
          job_options: write_request.job_options,
        }

        write_request.entries.map do |entry|
          write_request.target_class.new(
            entry.merge(
              queue: write_request.job_options[:queue],
              priority: write_request.job_options[:priority],
              run_at: write_request.job_options[:run_at],
              data: write_request.job_options[:tags] ? { tags: write_request.job_options[:tags] } : {},
            ),
          )
        end
      end
    end

    class Scope
      attr_reader :identifier, :job_options, :notify, :participate, :parent
      attr_reader :entries, :children, :error, :persister

      @identifier_counter = 0
      @identifier_mutex = Mutex.new

      class << self
        def next_identifier
          @identifier_mutex.synchronize do
            @identifier_counter += 1
            "bulk_enqueue_#{@identifier_counter}"
          end
        end

        def current
          stack.last
        end

        def stack
          Thread.current[THREAD_LOCAL_KEY] ||= []
        end
      end

      def initialize(job_options:, notify:, participate:, parent: nil, persister: nil)
        @identifier = self.class.next_identifier
        @job_options = job_options
        @notify = notify
        @participate = participate
        @parent = parent
        @persister = persister
        @entries = []
        @children = []
        @error = nil
        @state = :open
        @persister ||= Persister.new
      end

      def root?
        parent.nil?
      end

      def open?
        @state == :open
      end

      def failed?
        @state == :failed
      end

      def succeeded?
        @state == :succeeded || open?
      end

      def participating?
        participate
      end

      # The jobs scheduled directly in this scope, in scheduling order.
      def jobs
        entries.map { |entry| entry.reject { |key| key == :__bulk_sequence } }
      end

      def add_entry(attrs)
        raise Que::Error, "Can't enqueue into a #{@state} bulk enqueue scope (#{identifier})" unless open?
        entries << attrs.merge(:__bulk_sequence => Que::BulkEnqueue.next_entry_sequence)
      end

      def run(&block)
        self.class.stack << self

        begin
          block.call(self)
          @state = :succeeded

          if root?
            commit
          else
            self
          end
        rescue => error
          @error = error
          @state = :failed

          if root?
            raise
          else
            raise NestedBulkEnqueueFailed.new(self)
          end
        ensure
          self.class.stack.pop
        end
      end

      # Every entry this scope is responsible for, in true scheduling order,
      # flattening successful participating child scopes. Sequence numbers
      # capture interleaving across the parent and its nested scopes.
      def flattened_entries
        collected = collect_flattened_entries
        collected.sort_by! { |item| item[:entry][:__bulk_sequence] }
        collected
      end

      def write_requests
        # Walk the entries in true scheduling order, starting a new request
        # whenever the (class, options, notify) signature changes. Entries with
        # the same signature that are adjacent coalesce; a different batch
        # scheduled in between keeps them as separate requests so the order in
        # which work reaches the database matches the order it was scheduled.
        requests = []

        flattened_entries.each do |item|
          raw_entry = item[:entry]
          entry = raw_entry.reject { |key| key == :__bulk_sequence }
          scope = item[:scope]
          signature = scope.request_signature(entry)

          if requests.any? && requests.last[:signature] == signature
            requests.last[:entries] << entry
          else
            requests << {
              signature: signature,
              entries: [entry],
              first_sequence: raw_entry[:__bulk_sequence],
            }
          end
        end

        requests.map do |request|
          job_class, options, notify = request[:signature]
          WriteRequest.new(
            scope: self,
            job_class: job_class,
            job_options: options,
            notify: notify,
            entries: request[:entries],
            first_sequence: request[:first_sequence],
          )
        end
      end

      def request_signature(entry)
        [entry[:job_class], job_options, notify]
      end

      def collect_flattened_entries
        direct = entries.map { |entry| { entry: entry, scope: self } }

        direct.concat(
          children.flat_map do |child|
            if child.succeeded? && child.participating?
              child.collect_flattened_entries
            else
              []
            end
          end,
        )
      end

      def build_child(job_options:, notify:, participate:, persister:)
        child =
          self.class.new(
            job_options: job_options,
            notify: notify,
            participate: participate,
            parent: self,
            persister: persister,
          )
        children << child
        child
      end

      private

      def commit
        validate!

        requests = write_requests
        return [] if requests.empty?

        requests.flat_map { |request| persister.persist(request) }
      end

      def validate!
        entries_classes = entries.map { |entry| entry[:job_class] }.uniq
        if entries_classes.length > 1
          raise Que::Error, "When using .bulk_enqueue, all jobs enqueued must be of the same job class"
        end

        children.each do |child|
          next unless child.succeeded? && child.participating?

          child_classes = child.flattened_entries.map { |item| item[:entry][:job_class] }.uniq
          if child_classes.length > 1
            raise Que::Error, "When using .bulk_enqueue, all jobs enqueued must be of the same job class"
          end
        end
      end
    end
  end
end
