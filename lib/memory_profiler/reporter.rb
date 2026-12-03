# frozen_string_literal: true

require 'objspace'
module MemoryProfiler
  # Reporter is the top level API used for generating memory reports.
  #
  # @example Measure object allocation in a block
  #   report = Reporter.report(top: 50) do
  #     5.times { "foo" }
  #   end
  class Reporter
    class << self
      # Stack of active reporters. The first reporter owns the process wide
      # GC and ObjectSpace allocation tracing state; nested reporters share
      # that state while keeping independent scopes and filters.
      def reporters
        @reporters ||= []
      end

      def current_reporter
        reporters.last
      end

      def push_reporter(reporter)
        reporters << reporter
      end

      def pop_reporter(reporter)
        if reporters.last == reporter
          reporters.pop
        else
          reporters.delete(reporter)
        end
      end
    end

    attr_reader :top, :trace, :generation, :report_results

    def initialize(opts = {})
      @top          = opts[:top] || 50
      @trace        = opts[:trace] && Array(opts[:trace])
      @ignore_files = opts[:ignore_files] && Regexp.new(opts[:ignore_files])
      @allow_files  = opts[:allow_files] && /#{Array(opts[:allow_files]).join('|')}/
    end

    # Helper for generating new reporter and running against block.
    # @param [Hash] opts the options to create a report with
    # @option opts :top max number of entries to output
    # @option opts :trace a class or an array of classes you explicitly want to trace
    # @option opts :ignore_files a regular expression used to exclude certain files from tracing
    # @option opts :allow_files a string or array of strings to selectively include in tracing
    # @return [MemoryProfiler::Results]
    def self.report(opts = {}, &block)
      self.new(opts).run(&block)
    end

    def start
      Reporter.push_reporter(self)
      @generation = GC.count
      capture_existing_objects

      if outermost?
        3.times { GC.start }
        GC.start

        # GC.disable returns true when GC was already disabled, so remember
        # the original state and restore it when the outermost reporter stops.
        @gc_was_disabled = GC.disable
      end

      # Allocation tracing is reference counted in Ruby, so a nested
      # reporter's stop leaves the outer reporter's tracing active.
      ObjectSpace.trace_object_allocations_start
    end

    def stop
      return unless @generation

      ObjectSpace.trace_object_allocations_stop
      allocated = object_list(generation)
      retained = StatHash.new.compare_by_identity

      GC.enable if outermost? && !@gc_was_disabled

      # for whatever reason doing GC in a block is more effective at
      # freeing objects.
      # full_mark: true, immediate_mark: true, immediate_sweep: true are already default
      3.times { GC.start }
      # another start outside of the block to release the block
      GC.start

      # Caution: Do not allocate any new Objects between the call to GC.start and the completion of the retained
      #          lookups. It is likely that a new Object would reuse an object_id from a GC'd object.

      ObjectSpace.each_object do |obj|
        # Objects created before tracing was enabled have no allocation data.
        next unless ObjectSpace.allocation_generation(obj)
        # Allocation tracing is process wide. Scope is defined by the snapshot
        # of pre-existing objects in #object_list; here we keep objects that
        # survived and were observed as allocations for this reporter.
        found = allocated[obj.__id__]
        retained[obj.__id__] = found if found
      end
      # Clear only once every reporter has stopped, otherwise an inner
      # reporter would erase the allocation data the outer one still needs.
      ObjectSpace.trace_object_allocations_clear if outermost?

      @report_results = Results.new
      @report_results.register_results(allocated, retained, top)
      @report_results
    ensure
      @generation = nil
      Reporter.pop_reporter(self)
    end

    # Collects object allocation and memory of ruby code inside of passed block.
    def run(&block)
      start
      begin
        yield
      rescue Exception
        cleanup_on_exception
        raise
      else
        stop
      end
    end

    private

    def outermost?
      Reporter.reporters.first == self
    end

    # Records every object already alive when this reporter starts. Allocation
    # tracing is process wide, so a nested reporter must exclude objects that
    # an outer reporter (or the application) created before its scope began.
    def capture_existing_objects
      @existing_ids = {}
      loop do
        new_objects = 0
        ObjectSpace.each_object do |obj|
          id = obj.__id__
          unless @existing_ids[id]
            @existing_ids[id] = true
            new_objects += 1
          end
        end
        break if new_objects.zero?
      end
    end

    def cleanup_on_exception
      ObjectSpace.trace_object_allocations_stop
      GC.enable if outermost? && !@gc_was_disabled
      ObjectSpace.trace_object_allocations_clear if outermost?
    ensure
      @generation = nil
      Reporter.pop_reporter(self)
    end

    # Iterates through objects in memory of a given generation.
    # Stores results along with meta data of objects collected.
    def object_list(generation)
      helper = Helpers.new

      result = StatHash.new.compare_by_identity

      ObjectSpace.each_object do |obj|
        # Objects created before tracing was enabled have no allocation data.
        next unless ObjectSpace.allocation_generation(obj)
        next if @existing_ids && @existing_ids[obj.__id__]

        file = ObjectSpace.allocation_sourcefile(obj) || "(no name)"
        next if @ignore_files && @ignore_files =~ file
        next if @allow_files && !(@allow_files =~ file)

        klass = helper.object_class(obj)
        next if @trace && !trace.include?(klass)

        begin
          line       = ObjectSpace.allocation_sourceline(obj)
          location   = helper.lookup_location(file, line)
          class_name = helper.lookup_class_name(klass)
          gem        = helper.guess_gem(file)

          # we do memsize first to avoid freezing as a side effect and shifting
          # storage to the new frozen string, this happens on @hash[s] in lookup_string
          memsize = ObjectSpace.memsize_of(obj)
          string = klass == String ? helper.lookup_string(obj) : nil

          # compensate for API bug
          memsize = GC::INTERNAL_CONSTANTS[:RVALUE_SIZE] if memsize > 100_000_000_000
          result[obj.__id__] = MemoryProfiler::Stat.new(class_name, gem, file, location, memsize, string)
        rescue
          # give up if any any error occurs inspecting the object
        end
      end

      result
    end
  end
end
