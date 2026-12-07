# frozen_string_literal: true

# A sized thread-safe queue that holds ordered job sort_keys. Supports blocking
# while waiting for a job to become available, only returning jobs over a
# minimum priority, and stopping gracefully.

module Que
  class JobBuffer
    attr_reader :maximum_size, :priority_queues

    # How long a reservation holds buffer space before it expires. A
    # reservation is a promise that a set of jobs will be admitted to the
    # buffer - since the jobs still need to be locked and pushed before they
    # actually enter the buffer, the promise is given a time limit so that an
    # acquirer that never follows through doesn't hold space forever.
    DEFAULT_RESERVATION_TTL = 30.0

    # Since we use a mutex, which is not reentrant, we have to be a little
    # careful to not call a method that locks the mutex when we've already
    # locked it. So, as a general rule, public methods handle locking the mutex
    # when necessary, while private methods handle the actual underlying data
    # changes. This lets us reuse those private methods without running into
    # locking issues.

    def initialize(
      maximum_size:,
      priorities:
    )
      @maximum_size = Que.assert(Integer, maximum_size)
      Que.assert(maximum_size >= 0) { "maximum_size for a JobBuffer must be at least zero!" }

      @stop  = false
      @array = []
      @mutex = Mutex.new

      # Reservations that are currently holding buffer space, keyed by their
      # tokens. Reservations that have been fulfilled, released, or expired
      # are removed from this hash.
      @reservations = {}
      @next_reservation_token = 0

      @priority_queues = Hash[
        # Make sure that priority = nil sorts highest.
        priorities.sort_by{|p| p || MAXIMUM_PRIORITY}.map do |p|
          [p, PriorityQueue.new(priority: p, job_buffer: self)]
        end
      ].freeze
    end

    def push(*metajobs)
      Que.internal_log(:job_buffer_push, self) do
        {
          maximum_size:  maximum_size,
          ids:           metajobs.map(&:id),
          current_queue: to_a,
        }
      end

      sync { _push(metajobs) }
    end

    def shift(priority = nil)
      queue = priority_queues.fetch(priority) { raise Error, "not a permitted priority! #{priority}" }
      queue.pop || shift_job(priority)
    end

    def shift_job(priority = nil)
      sync { _shift_job(priority) }
    end

    def accept?(metajobs)
      metajobs.sort!

      sync do
        return [] if _stopping?

        _acceptable(metajobs)
      end
    end

    # Like accept?, but goes further and promises the accepted jobs admission
    # to the buffer: the space they will occupy is held (for a limited time)
    # so that no other caller can be promised the same space in the meantime.
    # Returns a Reservation - fulfill it once the jobs are locked and ready to
    # enter the buffer, or release it to give the space back.
    def reserve(metajobs, ttl: DEFAULT_RESERVATION_TTL)
      # Sort a copy, so that the order in which candidates are passed can't
      # affect what the reservation promises.
      metajobs = metajobs.sort

      Que.internal_log(:job_buffer_reserve, self) do
        {
          maximum_size:  maximum_size,
          ids:           metajobs.map(&:id),
          current_queue: to_a,
        }
      end

      sync do
        reservation =
          Reservation.new(
            job_buffer: self,
            batch:      metajobs,
            token:      (@next_reservation_token += 1),
            ttl:        ttl,
          )

        unless _stopping?
          reservation._hold(_acceptable(metajobs))
          @reservations[reservation.token] = reservation
        end

        reservation
      end
    end

    def waiting_count
      count = 0
      priority_queues.each_value do |pq|
        count += pq.waiting_count
      end
      count
    end

    def available_priorities
      hash = {}
      lowest_priority = true

      priority_queues.reverse_each do |priority, pq|
        count = pq.waiting_count

        if lowest_priority
          count += buffer_space
          lowest_priority = false
        end

        hash[priority || MAXIMUM_PRIORITY] = count if count > 0
      end

      hash
    end

    def buffer_space
      sync { _buffer_space }
    end

    # The number of jobs whose admission has been promised via reservations
    # but that haven't actually been pushed into the buffer yet. Compare
    # #size, which counts jobs that have actually entered the buffer.
    def reserved_count
      sync { _reserved_count }
    end

    def size
      sync { _size }
    end

    def to_a
      sync { @array.dup }
    end

    def stop
      sync { @stop = true }
      priority_queues.each_value(&:stop)
    end

    def clear
      sync { pop(_size) }
    end

    def stopping?
      sync { _stopping? }
    end

    def job_available?(priority)
      (job = @array.first) && job.priority_sufficient?(priority)
    end

    # The following two methods are called by Reservation objects, and
    # shouldn't be called directly.

    def _fulfill_reservation(reservation, metajobs)
      sync do
        # Reusing a settled reservation's confirmation must not insert its
        # jobs again - just return the original result.
        return reservation._fulfill_result if reservation._settled?

        metajobs = (metajobs || reservation._held).sort

        unheld_ids = metajobs.map(&:id) - reservation._held.map(&:id)
        unless unheld_ids.empty?
          raise Error, "Tried to fulfill a reservation with jobs it doesn't hold: #{unheld_ids.inspect}"
        end

        Que.internal_log(:job_buffer_fulfill, self) do
          {
            maximum_size: maximum_size,
            ids:          metajobs.map(&:id),
            token:        reservation.token,
          }
        end

        result = _push(metajobs)
        reservation._fulfill(metajobs)
        @reservations.delete(reservation.token)
        reservation._fulfill_result = result
        result
      end
    end

    def _release_reservation(reservation)
      sync do
        return [] if reservation._settled?

        reservation._release
        @reservations.delete(reservation.token)
        reservation._held
      end
    end

    private

    def _push(metajobs)
      return metajobs if _stopping?

      @array.concat(metajobs).sort!

      # Relying on the hash's contents being sorted, here.
      priority_queues.reverse_each do |_, pq|
        pq.populate do
          _shift_job(pq.priority)
        end
      end

      # If we passed the maximum buffer size, drop the lowest sort keys and
      # return their ids to be unlocked. Note that space held by reservations
      # doesn't count here - only jobs that have actually entered the buffer
      # can be displaced.
      overage = _size - maximum_size
      pop(overage) if overage > 0
    end

    # Which of the given (sorted) metajobs the buffer could currently admit,
    # taking both the jobs already in the buffer and the space held by
    # reservations into account. Jobs in the buffer can be displaced by more
    # important candidates, but space held by earlier reservations can't.
    def _acceptable(metajobs)
      start_index = _buffer_space
      start_index = 0 if start_index < 0
      final_index = metajobs.length - 1

      return metajobs if start_index > final_index
      index_to_lose = @array.length - 1

      start_index.upto(final_index) do |index|
        if index_to_lose >= 0 && (metajobs[index] <=> @array[index_to_lose]) < 0
          return metajobs if index == final_index
          index_to_lose -= 1
        else
          return metajobs.slice(0...index)
        end
      end

      []
    end

    def _buffer_space
      maximum_size - _size - _reserved_count
    end

    def _reserved_count
      count = 0
      now = monotonic_time

      @reservations.delete_if do |_, reservation|
        if reservation._expired?(now)
          true
        else
          count += reservation._held.count
          false
        end
      end

      count
    end

    def monotonic_time
      Process.clock_gettime(Process::CLOCK_MONOTONIC)
    end

    def pop(count)
      @array.pop(count)
    end

    def _shift_job(priority)
      if _stopping?
        false
      elsif (job = @array.first) && job.priority_sufficient?(priority)
        @array.shift
      end
    end

    def _size
      @array.size
    end

    def _stopping?
      !!@stop
    end

    def sync(&block)
      @mutex.synchronize(&block)
    end

    # A time-limited promise that a set of jobs will be admitted to the
    # buffer. Created via JobBuffer#reserve. The promised jobs only actually
    # enter the buffer once the reservation is fulfilled; until then they
    # merely hold space. If the acquirer gives up (e.g. it couldn't lock the
    # jobs), releasing the reservation frees the space and returns the
    # promised jobs, so that whatever locks were taken out on them can be
    # matched up and released. Reservations that are neither fulfilled nor
    # released eventually expire and stop holding space.
    class Reservation
      attr_reader \
        :job_buffer,
        :batch,
        :token,
        :fulfilled_metajobs,
        :released_metajobs

      def initialize(
        job_buffer:,
        batch:,
        token:,
        ttl:
      )
        @job_buffer = job_buffer
        @batch      = batch.freeze
        @token      = token
        @expires_at = monotonic_time + ttl

        @held               = [].freeze
        @fulfilled_metajobs = [].freeze
        @released_metajobs  = [].freeze
        @state              = :pending
        @_fulfill_result    = nil
      end

      # The jobs whose admission this reservation promises.
      def metajobs
        @held
      end

      # Push the promised jobs (or a subset of them, if only some could be
      # locked) into the buffer. Any promised jobs that aren't fulfilled are
      # released. Like JobBuffer#push, returns whatever jobs were displaced
      # from the buffer and need to be unlocked. Only has an effect the first
      # time it's called - afterwards it simply returns the original result.
      def fulfill(metajobs = nil)
        job_buffer._fulfill_reservation(self, metajobs)
      end

      # Give up the promised space without pushing anything. Returns the
      # promised jobs, so they can be matched back to whatever locks were
      # taken out on them.
      def release
        job_buffer._release_reservation(self)
      end

      def pending?
        @state == :pending
      end

      def fulfilled?
        @state == :fulfilled
      end

      def released?
        @state == :released
      end

      def settled?
        !pending?
      end

      def expired?
        pending? && monotonic_time >= @expires_at
      end

      # The methods below are for the JobBuffer's use only.

      def _hold(metajobs)
        @held = metajobs.freeze
      end

      def _held
        @held
      end

      def _settled?
        settled?
      end

      def _fulfill(metajobs)
        @state = :fulfilled
        fulfilled_ids = metajobs.map(&:id)
        @fulfilled_metajobs = metajobs.freeze
        @released_metajobs  = @held.reject { |mj| fulfilled_ids.include?(mj.id) }.freeze
      end

      def _release
        @state = :released
        @released_metajobs = @held
      end

      def _fulfill_result
        @_fulfill_result
      end

      def _fulfill_result=(result)
        @_fulfill_result = result
      end

      def _expired?(now)
        pending? && now >= @expires_at
      end

      private

      def monotonic_time
        Process.clock_gettime(Process::CLOCK_MONOTONIC)
      end
    end

    # A queue object dedicated to a specific worker priority. It's basically a
    # Queue object from the standard library, but it's able to reach into the
    # JobBuffer's buffer in order to satisfy a pop.
    class PriorityQueue
      attr_reader :job_buffer, :priority, :mutex

      def initialize(
        job_buffer:,
        priority:
      )
        @job_buffer = job_buffer
        @priority   = priority
        @waiting    = 0
        @stopping   = false
        @items      = [] # Items pending distribution to waiting threads.
        @mutex      = Mutex.new
        @cv         = ConditionVariable.new
      end

      def pop
        sync do
          loop do
            if @stopping
              return false
            elsif item = @items.pop
              return item
            elsif job_buffer.job_available?(priority)
              return false
            end

            @waiting += 1
            @cv.wait(mutex)
            @waiting -= 1
          end
        end
      end

      def stop
        sync do
          @stopping = true
          @cv.broadcast
        end
      end

      def populate
        sync do
          waiting_count.times do
            job = yield
            break if job.nil? # False would mean we're stopping.
            _push(job)
          end
        end
      end

      def waiting_count
        @waiting
      end

      private

      def sync(&block)
        mutex.synchronize(&block)
      end

      def _push(item)
        Que.assert(waiting_count > 0)
        @items << item
        @cv.signal
      end
    end
  end
end
