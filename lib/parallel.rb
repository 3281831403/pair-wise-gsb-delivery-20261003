# frozen_string_literal: true
require 'rbconfig'
require 'parallel/version'
require 'parallel/serializer'

module Parallel
  Stop = Object.new.freeze
  # Opt-in marker a producer returns when no new work is available right now.
  # Only recognized when the producer is driven through a Parallel::Cursor,
  # so producers that used to return Stop keep their old behavior everywhere.
  Wait = Object.new.freeze

  # Reasons a cursor-driven run stopped producing work.
  module StopReason
    # producer returned Parallel::Stop or the input range reached its end
    COMPLETE = :complete
    # producer returned Parallel::Wait and is waiting for new data to arrive
    WAITING = :waiting
  end

  class DeadWorker < StandardError
  end

  class Break < StandardError
    attr_reader :value

    def initialize(value = nil)
      super()
      @value = value
    end

    # marshal_dump that is used for ruby exceptions
    # avoid dumping the cause since nobody needs that and it can include undumpable exceptions
    def _dump(_depth)
      Marshal.dump(@value)
    end

    # marshal_load that is used for ruby exceptions
    def self._load(data)
      new(Marshal.load(data))
    end
  end

  class Kill < Break
  end

  class UndumpableException < StandardError
    attr_reader :backtrace

    def initialize(original)
      super("#{original.class}: #{original.message}")
      @backtrace = original.backtrace
    end
  end

  class ExceptionWrapper
    attr_reader :exception

    def initialize(exception)
      # Remove the bindings stack added by the better_errors gem,
      # because it cannot be marshalled
      if exception.instance_variable_defined? :@__better_errors_bindings_stack
        exception.send :remove_instance_variable, :@__better_errors_bindings_stack
      end

      @exception =
        begin
          Marshal.dump(exception) && exception
        rescue StandardError
          UndumpableException.new(exception)
        end
    end
  end

  class Worker
    attr_reader :pid, :read, :write
    attr_accessor :thread

    def initialize(read, write, pid, serializer)
      @read = read
      @write = write
      @pid = pid
      @serializer = serializer
    end

    def stop
      close_pipes
      wait # if it goes zombie, rather wait here to be able to debug
    end

    # might be passed to started_processes and simultaneously closed by another thread
    # when running in isolation mode, so we have to check if it is closed before closing
    def close_pipes
      read.close unless read.closed?
      write.close unless write.closed?
    end

    def work(data)
      begin
        @serializer.dump(data, write)
      rescue Errno::EPIPE
        raise DeadWorker
      end

      result = begin
        @serializer.load(read)
      rescue EOFError
        raise DeadWorker
      end
      raise result.exception if result.is_a?(ExceptionWrapper)
      result
    end

    private

    def wait
      Process.wait(pid)
    rescue Interrupt
      # process died
    end
  end

  # Persistable checkpoint for a producer-driven run.
  #
  # Only positions whose result has been confirmed (the :finish phase ran) are
  # advanced. Dispatched-but-unconfirmed positions stay in #pending, so a run
  # that ends mid-batch can be resumed without losing or double-settling work.
  #
  # The whole cursor is a plain value object: dump it (Marshal/JSON/YAML, ...)
  # between runs and pass it back in to resume.
  class Cursor
    # next index that has never been confirmed as delivered
    attr_reader :committed_index

    # index => item of work that was dispatched but never confirmed
    attr_reader :pending

    # index => item currently being worked on by a worker in the active run
    attr_reader :in_flight

    # why the last run stopped, see Parallel::StopReason (nil before any run)
    attr_reader :stop_reason

    # index => result for every position ever confirmed across all runs
    attr_reader :results

    def self._load(data)
      committed_index, pending, stop_reason, results, in_flight = Marshal.load(data)
      new(
        committed_index: committed_index,
        pending: pending,
        stop_reason: stop_reason,
        results: results,
        in_flight: in_flight
      )
    end

    def initialize(committed_index: 0, pending: nil, stop_reason: nil, results: nil, in_flight: nil)
      @committed_index = committed_index
      @pending = pending || {}
      @stop_reason = stop_reason
      @results = results || {}
      @in_flight = in_flight || {}
      @mutex = Mutex.new
    end

    # Marshal support, see Cursor._load
    def _dump(_depth)
      Marshal.dump([@committed_index, @pending, @stop_reason, @results, @in_flight])
    end

    # true when nothing is waiting to be settled and the producer reached its end
    def complete?
      @stop_reason == StopReason::COMPLETE && @pending.empty? && @in_flight.empty?
    end

    # true when the producer paused because it was waiting for new data
    def waiting?
      @stop_reason == StopReason::WAITING
    end

    # items dispatched but not yet confirmed, ordered by their position
    def pending_items
      @pending.sort.map(&:last)
    end

    # record that a brand-new position was handed to a worker
    def dispatch(index, item)
      @mutex.synchronize { dispatch_locked(index, item) }
    end

    # re-hand an unconfirmed position from an earlier run to a worker
    def redispatch(index)
      @mutex.synchronize { redispatch_locked(index) }
    end

    # lock-free variants used while the driver already holds the cursor mutex
    def dispatch_locked(index, item)
      @pending.delete(index)
      @in_flight[index] = item
    end

    def redispatch_locked(index)
      item = @in_flight[index] || @pending.delete(index)
      @in_flight[index] = item
      [item, index]
    end

    # called when a run ends: anything still running becomes pending again so
    # the next resume replays exactly the work that was never confirmed
    def requeue_in_flight
      @mutex.synchronize { requeue_in_flight_locked }
    end

    def requeue_in_flight_locked
      @in_flight.each { |index, item| @pending[index] = item }
      @in_flight.clear
    end

    # settle a finished position, advancing the contiguous confirmed frontier
    def confirm(index, item, result = nil)
      @mutex.synchronize { confirm_locked(index, result) }
    end

    def confirm_locked(index, result = nil)
      return unless @in_flight.delete(index) || @pending.delete(index)

      @results[index] = result

      # only the contiguous, in-order frontier advances the cursor, so a gap
      # (an unfinished older position) keeps every later position replayable
      @committed_index += 1 while @results.key?(@committed_index)
    end

    # positions already confirmed from an earlier run, never reworked on resume
    def committed?(index)
      index < @committed_index
    end

    def stop(reason)
      @mutex.synchronize { @stop_reason = reason }
    end

    # run a block while holding the cursor lock; the driver uses this so the
    # dispatch/redispatch bookkeeping stays atomic without re-locking
    def synchronize(&block)
      @mutex.synchronize(&block)
    end

    def stop_locked(reason)
      @stop_reason = reason
    end

    def committed_locked?(index)
      index < @committed_index
    end

    # position whose result was already confirmed, even if it lies ahead of the
    # contiguous frontier because an older position is still unfinished
    def confirmed_locked?(index)
      @results.key?(index)
    end

    def to_h
      {
        committed_index: @committed_index,
        pending: @pending.dup,
        in_flight: @in_flight.dup,
        stop_reason: @stop_reason,
        results: @results.dup
      }
    end
  end

  class JobFactory
    def initialize(source, mutex, cursor: nil)
      @cursor = cursor
      @lambda = (source.respond_to?(:call) && source) || queue_wrapper(source)
      @source = source.to_a unless @lambda # turn Range and other Enumerable-s into an Array
      @mutex = mutex
      @index = -1
      @stopped = false
      @waiting = false
      if @cursor
        raise ArgumentError, "cursors need a producer (lambda/Proc/Queue), not an enumerable source" unless producer?

        # the producer replays the full source from position 0; items mapping
        # to already-confirmed positions are consumed and skipped below, while
        # pending positions are redelivered to preserve their original indexes
        @index = -1
      end
    end

    def next
      if producer?
        next_from_producer
      else
        index = @mutex.synchronize { @index += 1 }
        return if index >= size
        item = @source[index]
        [item, index]
      end
    end

    # producer (lambda/Proc/Queue) driven dispatch. The producer is invoked
    # outside the lock so a blocking Queue#pop cannot deadlock the other
    # workers; only the index/cursor bookkeeping is synchronized.
    private def next_from_producer
      loop do
        return if @cursor ? @cursor.synchronize { @stopped || @waiting } : @stopped

        item = @lambda.call
        if Stop.equal?(item)
          stop_producer(StopReason::COMPLETE)
          return
        end

        if @cursor
          job = handle_cursor_item(item)
          return job if job
        else
          raise ArgumentError, "Parallel::Wait requires a cursor (use Parallel.map_with_cursor)" if Wait.equal?(item)

          index = @mutex.synchronize { @index += 1 }
          return [item, index]
        end
      end
    end

    # returns a [item, index] job, or nil when the item was skipped or the run
    # is now waiting for more data
    private def handle_cursor_item(item)
      @cursor.synchronize do
        if Wait.equal?(item)
          # wait-for-data is opt-in and only meaningful with a cursor
          @waiting = true
          @cursor.stop_locked(StopReason::WAITING)
          next nil
        end

        @waiting = false
        index = @index += 1
        # an unfinished position from an earlier run keeps its original item and
        # index; confirmed positions are consumed but skipped, even when the
        # replayed value happens to be identical to a fresh one
        if @cursor.pending.key?(index)
          @cursor.redispatch_locked(index)
        elsif @cursor.confirmed_locked?(index)
          next nil
        else
          @cursor.dispatch_locked(index, item)
          [item, index]
        end
      end
    end

    private def stop_producer(reason)
      if @cursor
        @cursor.synchronize do
          @stopped = true
          @cursor.stop_locked(reason)
        end
      else
        @mutex.synchronize { @stopped = true }
      end
    end

    def size
      if producer?
        Float::INFINITY
      else
        @source.size
      end
    end

    def cursor
      @cursor
    end

    # the producer asked to wait for more data instead of ending the run
    def waiting?
      @waiting
    end

    # generate item that is sent to workers
    # just index is faster + less likely to blow up with unserializable errors
    def pack(item, index)
      producer? ? [item, index] : index
    end

    # unpack item that is sent to workers
    def unpack(data)
      producer? ? data : [@source[data], data]
    end

    private

    def producer?
      @lambda
    end

    def queue_wrapper(array)
      array.respond_to?(:num_waiting) && array.respond_to?(:pop) && -> { array.pop(false) }
    end
  end

  class UserInterruptHandler
    INTERRUPT_SIGNAL = :SIGINT

    class << self
      # kill all these pids or threads if user presses Ctrl+c
      def kill_on_ctrl_c(pids, options)
        @to_be_killed ||= []
        old_interrupt = nil
        signal = options.fetch(:interrupt_signal, INTERRUPT_SIGNAL)

        if @to_be_killed.empty?
          old_interrupt = trap_interrupt(signal) do
            warn 'parallel: execution interrupted, exiting ...'
            @to_be_killed.flatten.each { |pid| kill(pid) }
          end
        end

        @to_be_killed << pids

        yield
      ensure
        @to_be_killed.pop # do not kill pids that could be used for new processes
        restore_interrupt(old_interrupt, signal) if @to_be_killed.empty?
      end

      def kill(thing)
        Process.kill(:KILL, thing)
      rescue Errno::ESRCH
        # some linux systems already automatically killed the children at this point
        # so we just ignore them not being there
      end

      private

      def trap_interrupt(signal)
        old = Signal.trap signal, 'IGNORE'

        Signal.trap signal do
          yield
          if !old || old == "DEFAULT"
            raise Interrupt
          else
            old.call
          end
        end

        old
      end

      def restore_interrupt(old, signal)
        Signal.trap signal, old
      end
    end
  end

  class << self
    def in_threads(options = { count: 2 })
      threads = []
      count, = extract_count_from_options(options)

      Thread.handle_interrupt(Exception => :never) do
        Thread.handle_interrupt(Exception => :immediate) do
          count.times do |i|
            threads << Thread.new { yield(i) }
          end
          threads.map(&:value)
        end
      ensure
        threads.each(&:kill)
      end
    end

    def in_processes(options = {}, &block)
      count, options = extract_count_from_options(options)
      count ||= processor_count
      map(0...count, options.merge(in_processes: count), &block)
    end

    def each(array, options = {}, &block)
      map(array, options.merge(discard_results: true), &block)
    end

    def any?(*args, &block)
      raise "You must provide a block when calling #any?" if block.nil?
      !each(*args) { |*a| raise Kill if block.call(*a) }
    end

    def all?(*args, &block)
      raise "You must provide a block when calling #all?" if block.nil?
      !!each(*args) { |*a| raise Kill unless block.call(*a) }
    end

    def each_with_index(array, options = {}, &block)
      each(array, options.merge(with_index: true), &block)
    end

    def map(source, options = {}, &block)
      options = options.dup
      options[:mutex] = Mutex.new

      if options.slice(:in_processes, :in_threads, :in_ractors).size > 1
        raise ArgumentError, "Use only one of `in_processes`, `in_threads`, or `in_ractors`."
      end

      if options[:in_ractors] ? block : options[:ractor]
        raise ArgumentError, "use either in_ractors with :ractor or a not in_ractors and block"
      end

      if RUBY_PLATFORM.include?('java') && !options[:in_processes]
        method = :in_threads
        size = options[method] || processor_count
      elsif options[:in_threads]
        method = :in_threads
        size = options[method]
      elsif options[:in_ractors]
        method = :in_ractors
        size = options[method]
      else
        method = :in_processes
        if Process.respond_to?(:fork)
          size = options[method] || processor_count
        else
          warn "parallel: Process.fork is not supported by this Ruby"
          size = 0
        end
      end

      raise ArgumentError, "worker count must be a non-negative Integer" unless size.is_a?(Integer) && size >= 0

      job_factory = JobFactory.new(source, options[:mutex], cursor: options[:cursor])
      size = [job_factory.size, size].min

      discard_results = options[:discard_results]

      # finish callback needs the results, careful to do that before add_progress_bar which adds finish
      options[:discard_results] = discard_results && !options[:finish]

      add_progress_bar!(job_factory, options)

      result =
        if size == 0
          block = ractor_block(options) if method == :in_ractors
          work_direct(job_factory, options, &block)
        elsif method == :in_threads
          work_in_threads(job_factory, options.merge(count: size), &block)
        elsif method == :in_ractors
          work_in_ractors(job_factory, options.merge(count: size))
        else
          work_in_processes(job_factory, options.merge(count: size), &block)
        end

      return result.value if result.is_a?(Break)
      raise result if result.is_a?(Exception)
      discard_results ? source : result
    end

    def map_with_index(array, options = {}, &block)
      map(array, options.merge(with_index: true), &block)
    end

    # Run a producer-driven batch while recording a resumable +cursor+.
    #
    # The producer must be a lambda/Proc/Queue and is called one item at a
    # time. Only positions whose work has been confirmed are advanced in the
    # cursor; everything still in flight stays in Cursor#pending together with
    # the Cursor#stop_reason, so a stopped batch can be resumed by reusing the
    # same cursor. Return Parallel::Wait from the producer (instead of
    # Parallel::Stop) to pause the run while waiting for new data.
    #
    # Returns the cursor; read Cursor#stop_reason, Cursor#pending and the
    # results collected during this run from it.
    def map_with_cursor(producer, cursor = Cursor.new, options = {}, &block)
      options = options.merge(cursor: cursor)
      map(producer, options, &block)
      cursor.requeue_in_flight
      cursor
    end

    # Like .map_with_cursor but discards the per-run results and keeps the
    # cursor as the source of truth for what was settled.
    def each_with_cursor(producer, cursor = Cursor.new, options = {}, &block)
      map_with_cursor(producer, cursor, options.merge(discard_results: true), &block)
    end

    def flat_map(...)
      map(...).flatten(1)
    end

    def filter_map(...)
      map(...).select { |value| value }
    end

    # Number of physical processor cores on the current system.
    def physical_processor_count
      @physical_processor_count ||= begin
        ppc =
          case RbConfig::CONFIG["target_os"]
          when /darwin[12]/
            IO.popen("/usr/sbin/sysctl -n hw.physicalcpu").read.to_i
          when /linux/
            cores = {} # unique physical ID / core ID combinations
            phy = 0
            File.read("/proc/cpuinfo").scan(/^physical id.*|^core id.*/) do |ln|
              if ln.start_with?("physical")
                phy = ln[/\d+/]
              elsif ln.start_with?("core")
                cid = "#{phy}:#{ln[/\d+/]}"
                cores[cid] = true unless cores[cid]
              end
            end
            cores.count
          when /mswin|mingw/
            physical_processor_count_windows
          else
            processor_count
          end
        # fall back to logical count if physical info is invalid
        ppc > 0 ? ppc : processor_count
      end
    end

    # Number of processors seen by the OS or value considering CPU quota if the process is inside a cgroup,
    # used for process scheduling
    def processor_count
      @processor_count ||= Integer(ENV['PARALLEL_PROCESSOR_COUNT'] || available_processor_count)
    end

    def worker_number
      Thread.current[:parallel_worker_number]
    end

    # TODO: this does not work when doing threads in forks, so should remove and yield the number instead if needed
    def worker_number=(worker_num)
      Thread.current[:parallel_worker_number] = worker_num
    end

    private

    def physical_processor_count_windows
      # Get-CimInstance introduced in PowerShell 3 or earlier: https://learn.microsoft.com/en-us/previous-versions/powershell/module/cimcmdlets/get-ciminstance?view=powershell-3.0
      result = run(
        'powershell -command "Get-CimInstance -ClassName Win32_Processor -Property NumberOfCores ' \
        '| Select-Object -Property NumberOfCores"'
      )
      if !result || $?.exitstatus != 0
        # fallback to deprecated wmic for older systems
        result = run("wmic cpu get NumberOfCores")
      end
      if !result || $?.exitstatus != 0
        # Bail out if both commands returned something unexpected
        warn "parallel: guessing physical processor count"
        processor_count
      else
        # powershell: "\nNumberOfCores\n-------------\n            4\n\n\n"
        # wmic:       "NumberOfCores  \n\n4              \n\n\n\n"
        result.scan(/\d+/).map(&:to_i).reduce(:+)
      end
    end

    def run(command)
      IO.popen(command, &:read)
    rescue Errno::ENOENT
      # Ignore
    end

    def add_progress_bar!(job_factory, options)
      if (progress_options = options[:progress])
        raise "Progressbar can only be used with array like items" if job_factory.size == Float::INFINITY
        require 'ruby-progressbar'

        if progress_options == true
          progress_options = { title: "Progress" }
        elsif progress_options.respond_to? :to_str
          progress_options = { title: progress_options.to_str }
        end

        progress_options = {
          total: job_factory.size,
          format: '%t |%E | %B | %a'
        }.merge(progress_options)

        progress = ProgressBar.create(progress_options)
        old_finish = options[:finish]
        options[:finish] = lambda do |item, i, result|
          old_finish.call(item, i, result) if old_finish
          progress.increment
        end
      end
    end

    def work_direct(job_factory, options, &block)
      previous_worker_number = worker_number
      self.worker_number = 0
      results = []
      exception = nil
      begin
        while (set = job_factory.next)
          break if job_factory.waiting?
          item, index = set
          result = with_instrumentation(item, index, options) do
            call_with_index(item, index, options, &block)
          end
          confirm_cursor(item, index, result, options)
          results << result unless options[:discard_results]
        end
      rescue StandardError
        exception = $!
      end
      exception || results
    ensure
      self.worker_number = previous_worker_number
    end

    def work_in_threads(job_factory, options, &block)
      raise "interrupt_signal is no longer supported for threads" if options[:interrupt_signal]
      results = []
      results_mutex = Mutex.new # arrays are not thread-safe on jRuby
      exception = nil

      in_threads(options) do |worker_num|
        self.worker_number = worker_num
        # as long as there are more jobs, work on one of them
        while !exception && (set = job_factory.next)
          break if job_factory.waiting?
          begin
            item, index = set
            result = with_instrumentation item, index, options do
              call_with_index(item, index, options, &block)
            end
            confirm_cursor(item, index, result, options)
            results_mutex.synchronize { results[index] = result } unless options[:discard_results]
          rescue StandardError
            exception = $!
          end
        end
      end

      exception || results
    end

    def work_in_ractors(job_factory, options)
      exception = nil
      results = []
      results_mutex = Mutex.new # arrays are not thread-safe on jRuby

      callback = options[:ractor]
      if block_given? || !callback
        raise ArgumentError, "pass the code you want to execute as `ractor: [ClassName, :method_name]`"
      end

      use_port = defined?(Ractor::Port)

      # build
      ports = {} # port (ruby 4+) or ractor (ruby 3) => ractor
      options.fetch(:count).times do
        port, ractor = ractor_build(use_port)
        ports[port] = ractor
      end

      begin
        # start by sending 1 item each
        ports.dup.each do |port, ractor|
          if (job = job_factory.next)
            ractor_send ractor, callback, job, options
          else # not enough work, `receive` would hang
            ractor_stop ractor
            ports.delete port
          end
        end

        # receive result and send new items
        while (job = job_factory.next)
          # receive result
          done_port, (exception, result, item_prev, index_prev) = Ractor.select(*ports.keys)
          done_ractor = ports[done_port]
          if exception
            ractor_stop done_ractor
            ports.delete done_port
            break
          end
          ractor_result item_prev, index_prev, result, results, results_mutex, options

          # send new
          ractor_send done_ractor, callback, job, options
        end

        # finish by receiving the last results
        ports.dup.each do |port, ractor|
          (new_exception, result, item, index) = use_port ? port.receive : ractor.take
          exception ||= new_exception
          ractor_result item, index, result, results, results_mutex, options unless new_exception
          ractor_stop ractor
          ports.delete port
        end
      ensure # close any ports that remained open in case something blew up
        ports.each_value do |ractor|
          ractor_stop(ractor)
          ractor.take unless use_port
        rescue Ractor::ClosedError, Ractor::RemoteError
          nil
        end
      end

      exception || results
    end

    # ractors cannot execute blocks, so run the callback directly when not using ractors
    def ractor_block(options)
      klass, method_name = options[:ractor] ||
        raise(ArgumentError, "pass the code you want to execute as `ractor: [ClassName, :method_name]`")
      ->(*args) { klass.send(method_name, *args) }
    end

    def ractor_build(use_port)
      args = use_port ? [Ractor::Port.new] : []
      ractor = Ractor.new(*args) do |port|
        loop do
          (klass, method_name), item, index, with_index, discard_results = receive
          break if index == :break
          begin
            value = with_index ? klass.send(method_name, item, index) : klass.send(method_name, item)
            value = nil if discard_results
            result = [nil, value, item, index]
          rescue StandardError => e
            result = [e, nil, item, index]
          end
          if port
            port.send result
          else
            Ractor.yield result
          end
        end
      end
      [use_port ? args.first : ractor, ractor]
    end

    def ractor_result(item, index, result, results, results_mutex, options)
      instrument_finish item, index, result, options
      options[:cursor]&.confirm(index, item, result)
      results_mutex.synchronize { results[index] = result } unless options[:discard_results]
    end

    def ractor_send(ractor, callback, job, options)
      item, index = job
      instrument_start item, index, options
      ractor.send [callback, item, index, options[:with_index], options[:discard_results]]
    end

    def ractor_stop(ractor)
      ractor.send([[nil, nil], nil, :break])
    rescue Ractor::ClosedError
      nil
    end

    def work_in_processes(job_factory, options, &blk)
      workers = create_workers(job_factory, options, &blk)
      results = []
      results_mutex = Mutex.new # arrays are not thread-safe
      exception = nil

      UserInterruptHandler.kill_on_ctrl_c(workers.map(&:pid), options) do
        in_threads(options) do |i|
          worker = workers[i]
          worker.thread = Thread.current
          worked = false

          begin
            loop do
              break if exception
              item, index = job_factory.next
              break if job_factory.waiting?
              break unless index

              if options[:isolation]
                worker = replace_worker(job_factory, workers, i, options, blk) if worked
                worked = true
                worker.thread = Thread.current
              end

              begin
                result = with_instrumentation item, index, options do
                  worker.work(job_factory.pack(item, index))
                end
                # arrays are not threads safe on jRuby
                confirm_cursor(item, index, result, options)
                results_mutex.synchronize { results[index] = result } unless options[:discard_results]
              rescue StandardError => e
                exception = e
                if exception.is_a?(Kill)
                  (workers - [worker]).each do |w|
                    w.thread&.kill
                    UserInterruptHandler.kill(w.pid)
                  end
                end
              end
            end
          ensure
            worker.stop
          end
        end
      end

      exception || results
    end

    def replace_worker(job_factory, workers, index, options, blk)
      options[:mutex].synchronize do
        # old worker is no longer used ... stop it
        worker = workers[index]
        worker.stop

        # create a new replacement worker
        running = workers - [worker]
        workers[index] = worker(job_factory, options.merge(started_workers: running, worker_number: index), &blk)
      end
    end

    def create_workers(job_factory, options, &block)
      workers = []
      Array.new(options[:count]).each_with_index do |_, i|
        workers << worker(job_factory, options.merge(started_workers: workers, worker_number: i), &block)
      end
      workers
    rescue Exception # rubocop:disable Lint/RescueException
      workers.each do |worker|
        worker.stop
      rescue StandardError
        nil
      end
      raise
    end

    def worker(job_factory, options, &block)
      child_read, parent_write = IO.pipe
      parent_read, child_write = IO.pipe
      options[:serializer] ||= Serializer::Marshal

      pid = Process.fork do
        self.worker_number = options[:worker_number]

        begin
          options.delete(:started_workers).each(&:close_pipes)

          parent_write.close
          parent_read.close

          process_incoming_jobs(child_read, child_write, job_factory, options, &block)
        ensure
          child_read.close
          child_write.close # also flushes results buffered in child_write
        end

        # skip at_exit hooks and VM teardown, which are slow in large processes
        exit!(0) if options[:exit!]
      end

      child_read.close
      child_write.close

      Worker.new(parent_read, parent_write, pid, options[:serializer])
    rescue Exception # rubocop:disable Lint/RescueException
      [child_read, parent_write, parent_read, child_write].compact.each do |io|
        io.close unless io.closed?
      end
      if pid
        UserInterruptHandler.kill(pid)
        begin
          Process.wait(pid)
        rescue Errno::ECHILD
          nil
        end
      end
      raise
    end

    def process_incoming_jobs(read, write, job_factory, options, &block)
      serializer = options.fetch(:serializer)
      until read.eof?
        data = serializer.load(read)
        item, index = job_factory.unpack(data)

        result =
          begin
            call_with_index(item, index, options, &block)
          # https://github.com/rspec/rspec-support/blob/673133cdd13b17077b3d88ece8d7380821f8d7dc/lib/rspec/support.rb#L132-L140
          rescue NoMemoryError, SignalException, Interrupt, SystemExit # rubocop:disable Lint/ShadowedException
            raise $!
          rescue Exception # rubocop:disable Lint/RescueException
            ExceptionWrapper.new($!)
          end

        begin
          serializer.dump(result, write)
        rescue Errno::EPIPE
          return # parent thread already dead
        end
      end
    end

    # options is either a Integer or a Hash with :count
    def extract_count_from_options(options)
      if options.is_a?(Hash)
        count = options[:count]
      else
        count = options
        options = {}
      end
      [count, options]
    end

    def call_with_index(item, index, options, &block)
      args = [item]
      args << index if options[:with_index]
      results = block.call(*args)
      if options[:discard_results]
        nil # avoid GC overhead of passing large results around
      else
        results
      end
    end

    def with_instrumentation(item, index, options)
      instrument_start(item, index, options)
      result = yield
      instrument_finish(item, index, result, options)
      result unless options[:discard_results]
    end

    def instrument_finish(item, index, result, options)
      return unless (on_finish = options[:finish])
      return instrument_finish_in_order(item, index, result, options) if options[:finish_in_order]
      options[:mutex].synchronize { on_finish.call(item, index, result) }
    end

    # settle a finished position on the cursor (no-op for non-cursor runs)
    def confirm_cursor(item, index, result, options)
      options[:cursor]&.confirm(index, item, result)
    end

    # yield results in the order of the input items
    # needs to use `options` to store state between executions
    # needs to use `done` index since a nil result would also be valid
    def instrument_finish_in_order(item, index, result, options)
      options[:mutex].synchronize do
        # initialize our state
        options[:finish_done] ||= []
        options[:finish_expecting] ||= 0 # we wait for item at index 0

        # store current result
        options[:finish_done][index] = [item, result]

        # yield all results that are now in order
        break unless index == options[:finish_expecting]
        index.upto(options[:finish_done].size).each do |i|
          break unless (done = options[:finish_done][i])
          options[:finish_done][i] = nil # allow GC to free this item and result
          options[:finish].call(done[0], i, done[1])
          options[:finish_expecting] += 1
        end
      end
    end

    def instrument_start(item, index, options)
      return unless (on_start = options[:start])
      options[:mutex].synchronize { on_start.call(item, index) }
    end

    def available_processor_count
      gem 'concurrent-ruby', '>= 1.3.4'
      require 'concurrent-ruby'
      Concurrent.available_processor_count.floor
    rescue LoadError
      require 'etc'
      Etc.nprocessors
    end
  end
end
