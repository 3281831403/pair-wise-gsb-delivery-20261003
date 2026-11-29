require 'ostruct'

# An in-memory backend suitable only for testing. Tries to behave as if it were an ORM.
module Delayed
  module Backend
    module Test
      class Job
        attr_accessor :id
        attr_accessor :priority
        attr_accessor :attempts
        attr_accessor :handler
        attr_accessor :last_error
        attr_accessor :run_at
        attr_accessor :locked_at
        attr_accessor :locked_by
        attr_accessor :failed_at
        attr_accessor :queue

        include Delayed::Backend::Base

        cattr_accessor :id
        self.id = 0

        def initialize(hash = {})
          self.attempts = 0
          self.priority = 0
          self.id = (self.class.id += 1)
          hash.each { |k, v| send(:"#{k}=", v) }
        end

        def self.all
          @jobs ||= []
        end

        def self.count
          all.size
        end

        def self.delete_all
          all.clear
        end

        def self.create(attrs = {})
          new(attrs).tap do |o|
            o.save
          end
        end

        def self.create!(*args)
          create(*args)
        end

        def self.clear_locks!(worker_name)
          all.select { |j| j.locked_by == worker_name }.each do |j|
            j.locked_by = nil
            j.locked_at = nil
          end
        end

        # Reserve using the reserving worker's own queue/priority settings so
        # several workers with different settings can coexist in one process.
        def self.reserve(worker, max_run_time = Worker.max_run_time)
          # We get up to read_ahead jobs from the db. In case we cannot get exclusive access to a job we try the next.
          # this leads to a more even distribution of jobs across the worker processes
          find_available(worker.name, worker.read_ahead, max_run_time, worker).detect do |job|
            job.lock_exclusively!(max_run_time, worker.name)
          end
        end

        # Find a few candidate jobs to run (in case some immediately get locked by others).
        def self.find_available(worker_name, limit = 5, max_run_time = Worker.max_run_time, worker = nil) # rubocop:disable CyclomaticComplexity, PerceivedComplexity
          jobs = all.select do |j|
            j.run_at <= db_time_now &&
              (j.locked_at.nil? || j.locked_at < db_time_now - max_run_time || j.locked_by == worker_name) &&
              !j.failed?
          end
          max_priority = worker ? worker.max_priority : Worker.max_priority
          min_priority = worker ? worker.min_priority : Worker.min_priority
          queues       = worker ? worker.queues       : Worker.queues
          jobs.select! { |j| j.priority <= max_priority } if max_priority
          jobs.select! { |j| j.priority >= min_priority } if min_priority
          jobs.select! { |j| queues.include?(j.queue) } if queues.any?
          jobs.sort_by! { |j| [j.priority, j.run_at] }[0..limit - 1]
        end

        # Lock this job for this worker.
        # Returns true if we have the lock, false otherwise.
        def lock_exclusively!(_max_run_time, worker)
          now = self.class.db_time_now
          if locked_by != worker
            # We don't own this job so we will update the locked_by name and the locked_at
            self.locked_at = now
            self.locked_by = worker
          end

          true
        end

        def self.db_time_now
          Time.current
        end

        def destroy
          self.class.all.delete(self)
        end

        def save
          self.run_at ||= Time.current

          self.class.all << self unless self.class.all.include?(self)
          true
        end

        def save!
          save
        end

        def reload
          reset
          self
        end
      end
    end
  end
end
