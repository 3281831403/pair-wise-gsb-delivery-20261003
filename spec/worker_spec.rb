require 'helper'

describe Delayed::Worker do
  describe 'backend=' do
    before do
      @clazz = Class.new
      Delayed::Worker.backend = @clazz
    end

    after do
      Delayed::Worker.backend = :test
    end

    it 'sets the Delayed::Job constant to the backend' do
      expect(Delayed::Job).to eq(@clazz)
    end

    it 'sets backend with a symbol' do
      Delayed::Worker.backend = :test
      expect(Delayed::Worker.backend).to eq(Delayed::Backend::Test::Job)
    end
  end

  describe 'job_say' do
    before do
      @worker = Delayed::Worker.new
      @job = double('job', :id => 123, :name => 'ExampleJob', :queue => nil)
    end

    it 'logs with job name and id' do
      expect(@job).to receive(:queue)
      expect(@worker).to receive(:say).
        with('Job ExampleJob (id=123) message', Delayed::Worker.default_log_level)
      @worker.job_say(@job, 'message')
    end

    it 'logs with job name, queue and id' do
      expect(@job).to receive(:queue).and_return('test')
      expect(@worker).to receive(:say).
        with('Job ExampleJob (id=123) (queue=test) message', Delayed::Worker.default_log_level)
      @worker.job_say(@job, 'message')
    end

    it 'has a configurable default log level' do
      Delayed::Worker.default_log_level = 'error'

      expect(@worker).to receive(:say).
        with('Job ExampleJob (id=123) message', 'error')
      @worker.job_say(@job, 'message')
    end
  end

  context 'worker read-ahead' do
    before do
      @read_ahead = Delayed::Worker.read_ahead
    end

    after do
      Delayed::Worker.read_ahead = @read_ahead
    end

    it 'reads five jobs' do
      expect(Delayed::Job).to receive(:find_available).with(anything, 5, anything).and_return([])
      Delayed::Job.reserve(Delayed::Worker.new)
    end

    it 'reads a configurable number of jobs' do
      Delayed::Worker.read_ahead = 15
      expect(Delayed::Job).to receive(:find_available).with(anything, Delayed::Worker.read_ahead, anything).and_return([])
      Delayed::Job.reserve(Delayed::Worker.new)
    end
  end

  context 'worker exit on complete' do
    before do
      Delayed::Worker.exit_on_complete = true
    end

    after do
      Delayed::Worker.exit_on_complete = false
    end

    it 'exits the loop when no jobs are available' do
      worker = Delayed::Worker.new
      Timeout.timeout(2) do
        worker.start
      end
    end
  end

  context 'worker job reservation' do
    before do
      Delayed::Worker.exit_on_complete = true
    end

    after do
      Delayed::Worker.exit_on_complete = false
    end

    it 'handles error during job reservation' do
      expect(Delayed::Job).to receive(:reserve).and_raise(Exception)
      Delayed::Worker.new.work_off
    end

    it 'gives up after 10 backend failures' do
      expect(Delayed::Job).to receive(:reserve).exactly(10).times.and_raise(Exception)
      worker = Delayed::Worker.new
      9.times { worker.work_off }
      expect { worker.work_off }.to raise_exception Delayed::FatalBackendError
    end

    it 'allows the backend to attempt recovery from reservation errors' do
      expect(Delayed::Job).to receive(:reserve).and_raise(Exception)
      expect(Delayed::Job).to receive(:recover_from).with(instance_of(Exception))
      Delayed::Worker.new.work_off
    end
  end

  context '#say' do
    before(:each) do
      @worker = Delayed::Worker.new
      @worker.name = 'ExampleJob'
      @worker.logger = double('job')
      time = Time.now
      allow(Time).to receive(:now).and_return(time)
      @text = 'Job executed'
      @worker_name = '[Worker(ExampleJob)]'
      @expected_time = time.strftime('%FT%T%z')
    end

    after(:each) do
      @worker.logger = nil
    end

    shared_examples_for 'a worker which logs on the correct severity' do |severity|
      it "logs a message on the #{severity[:level].upcase} level given a string" do
        expect(@worker.logger).to receive(:send).
          with(severity[:level], "#{@expected_time}: #{@worker_name} #{@text}")
        @worker.say(@text, severity[:level])
      end

      it "logs a message on the #{severity[:level].upcase} level given a fixnum" do
        expect(@worker.logger).to receive(:send).
          with(severity[:level], "#{@expected_time}: #{@worker_name} #{@text}")
        @worker.say(@text, severity[:index])
      end
    end

    severities = [{:index => 0, :level => 'debug'},
                  {:index => 1, :level => 'info'},
                  {:index => 2, :level => 'warn'},
                  {:index => 3, :level => 'error'},
                  {:index => 4, :level => 'fatal'},
                  {:index => 5, :level => 'unknown'}]
    severities.each do |severity|
      it_behaves_like 'a worker which logs on the correct severity', severity
    end

    it 'logs a message on the default log\'s level' do
      expect(@worker.logger).to receive(:send).
        with('info', "#{@expected_time}: #{@worker_name} #{@text}")
      @worker.say(@text, Delayed::Worker.default_log_level)
    end
  end

  describe 'plugin registration' do
    it 'does not double-register plugins on worker instantiation' do
      performances = 0
      plugin = Class.new(Delayed::Plugin) do
        callbacks do |lifecycle|
          lifecycle.before(:enqueue) { performances += 1 }
        end
      end
      Delayed::Worker.plugins << plugin

      Delayed::Worker.new
      Delayed::Worker.new
      Delayed::Worker.lifecycle.run_callbacks(:enqueue, nil) {}

      expect(performances).to eq(1)
    end
  end

  describe 'per-worker reservation scope' do
    # Drive the real worker loop through the repository's own backend so the
    # filtering, locking and ordering rules all participate.
    before do
      Delayed::Worker.min_priority = nil
      Delayed::Worker.max_priority = nil
      Delayed::Worker.queues = []
      Delayed::Worker.read_ahead = Delayed::Worker::DEFAULT_READ_AHEAD
      ScopedReservationJob.executed = []
      Delayed::Job.delete_all
      Delayed::Worker.delay_jobs = true
    end

    def enqueue(queue, priority, label, run_at = nil)
      options = {:payload_object => ScopedReservationJob.new(label),
                 :queue => queue, :priority => priority}
      options[:run_at] = run_at if run_at
      Delayed::Job.enqueue(options)
    end

    # A: io queue, priority <= 2. B: cpu queue, priority >= 5.
    def io_worker
      Delayed::Worker.new(:queues => ['io'], :max_priority => 2, :read_ahead => 10)
    end

    def cpu_worker
      Delayed::Worker.new(:queues => ['cpu'], :min_priority => 5, :read_ahead => 10)
    end

    def snapshot_globals
      [Delayed::Worker.queues, Delayed::Worker.min_priority,
       Delayed::Worker.max_priority, Delayed::Worker.read_ahead,
       Delayed::Worker.sleep_delay]
    end

    shared_examples 'interleaved scoped workers' do |io_first|
      it "keeps every worker in its own lane (io worker created #{io_first ? 'first' : 'last'})" do
        globals = snapshot_globals
        now = Delayed::Job.db_time_now

        # --- first worker is created, then driven ---
        first = io_first ? io_worker : cpu_worker

        if io_first
          enqueue('io', 0, 'io-p0', now)
          # Same priority, but the original ordering differs by run_at.
          enqueue('io', 1, 'io-p1-newer', now)
          enqueue('io', 1, 'io-p1-older', now - 1.minute)
          enqueue('io', 2, 'io-p2', now)
          enqueue('io', 3, 'io-p3-out', now)
        else
          enqueue('cpu', 5, 'cpu-p5', now)
          # Same priority, different original ordering.
          enqueue('cpu', 6, 'cpu-p6-newer', now)
          enqueue('cpu', 6, 'cpu-p6-older', now - 1.minute)
          enqueue('cpu', 9, 'cpu-p9', now)
          enqueue('cpu', 4, 'cpu-p4-out', now)
        end

        first.work_off
        if io_first
          expect(ScopedReservationJob.executed).to eq(%w[io-p0 io-p1-older io-p1-newer io-p2])
        else
          expect(ScopedReservationJob.executed).to eq(%w[cpu-p5 cpu-p6-older cpu-p6-newer cpu-p9])
        end

        # --- the second worker is created, then driven ---
        second = io_first ? cpu_worker : io_worker

        if io_first
          enqueue('cpu', 5, 'cpu-p5', now)
          enqueue('cpu', 6, 'cpu-p6-newer', now)
          enqueue('cpu', 6, 'cpu-p6-older', now - 1.minute)
          enqueue('cpu', 9, 'cpu-p9', now)
          enqueue('cpu', 4, 'cpu-p4-out', now)
        else
          enqueue('io', 0, 'io-p0', now)
          enqueue('io', 1, 'io-p1-newer', now)
          enqueue('io', 1, 'io-p1-older', now - 1.minute)
          enqueue('io', 2, 'io-p2', now)
          enqueue('io', 3, 'io-p3-out', now)
        end

        before_second = ScopedReservationJob.executed.dup
        second.work_off
        newly_run = ScopedReservationJob.executed - before_second

        if io_first
          expect(newly_run).to eq(%w[cpu-p5 cpu-p6-older cpu-p6-newer cpu-p9])
          expect(ScopedReservationJob.executed).not_to include('cpu-p4-out')
        else
          expect(newly_run).to eq(%w[io-p0 io-p1-older io-p1-newer io-p2])
          expect(ScopedReservationJob.executed).not_to include('io-p3-out')
        end

        # --- the default-only worker C picks up only the out-of-bound jobs ---
        c = Delayed::Worker.new
        c.work_off
        remaining = ScopedReservationJob.executed - before_second - newly_run
        expect(remaining).to match_array(%w[io-p3-out cpu-p4-out])

        # Global configuration is untouched by constructing or driving workers.
        expect(snapshot_globals).to eq(globals)
      end
    end

    it_behaves_like 'interleaved scoped workers', true
    it_behaves_like 'interleaved scoped workers', false

    it 'does not let a later Worker.new overwrite an earlier worker' do
      a = io_worker
      cpu_worker

      expect(a.queues).to eq(['io'])
      expect(a.max_priority).to eq(2)
      expect(a.min_priority).to be_nil
      expect(a.read_ahead).to eq(10)
    end

    it 'treats an explicit empty queue list as unrestricted' do
      worker = Delayed::Worker.new(:queues => [])
      enqueue('anything', 0, 'any-job')
      worker.work_off
      expect(ScopedReservationJob.executed).to eq(['any-job'])
    end

    it 'honours an explicit priority of zero' do
      worker = Delayed::Worker.new(:min_priority => 0)
      expect(worker.min_priority).to eq(0)
      enqueue('io', 0, 'zero-priority')
      enqueue('io', -1, 'negative-priority')
      worker.work_off
      expect(ScopedReservationJob.executed).to eq(['zero-priority'])
    end

    it 'treats a nil priority as unset but zero as a value' do
      Delayed::Worker.min_priority = 3
      unset = Delayed::Worker.new(:min_priority => nil)
      zero = Delayed::Worker.new(:min_priority => 0)

      expect(unset.min_priority).to eq(3)
      expect(zero.min_priority).to eq(0)
    end

    it 'uses the global defaults for options a worker did not set' do
      Delayed::Worker.queues = ['global']
      Delayed::Worker.min_priority = 1
      Delayed::Worker.read_ahead = 9
      worker = Delayed::Worker.new(:max_priority => 5)

      expect(worker.queues).to eq(['global'])
      expect(worker.min_priority).to eq(1)
      expect(worker.read_ahead).to eq(9)
      expect(worker.max_priority).to eq(5)
    end

    it 'preserves the original ordering among equal priorities' do
      worker = Delayed::Worker.new(:queues => ['io'], :read_ahead => 10)
      first = enqueue('io', 1, 'first')
      second = enqueue('io', 1, 'second')
      # Make the second job look older so tie-breaking by run_at is
      # observable and stable in both directions.
      first.run_at = Delayed::Job.db_time_now
      second.run_at = Delayed::Job.db_time_now - 1.minute

      worker.work_off
      expect(ScopedReservationJob.executed).to eq(%w[second first])
    end

    it 'keeps looking for its own jobs when a lock is lost' do
      worker = Delayed::Worker.new(:queues => ['io'], :max_priority => 2, :read_ahead => 5)

      lost = enqueue('io', 0, 'lock-lost')
      enqueue('io', 1, 'lock-won')
      # An ineligible job is present too; the worker must never lock or run it.
      ineligible = enqueue('cpu', 0, 'ineligible')

      # Someone else always holds the first candidate. The worker must give up
      # on that job and move to the next eligible one instead of stalling.
      allow(lost).to receive(:lock_exclusively!).and_return(false)

      worker.work_off

      expect(ScopedReservationJob.executed).to eq(['lock-won'])
      expect(lost.locked_by).to be_nil
      expect(ineligible.locked_by).to be_nil
      expect(lost.attempts).to eq(0)
    end

    it 'reports the same filters through the backend while reserving' do
      worker = Delayed::Worker.new(:queues => ['io'], :max_priority => 2)
      globals = snapshot_globals
      seen = nil
      globals_during = nil
      allow(Delayed::Job).to receive(:find_available).and_wrap_original do |original, *args|
        seen = Delayed::Worker.current_reservation
        globals_during = snapshot_globals
        original.call(*args)
      end

      enqueue('io', 0, 'io-job')
      worker.work_off

      expect(seen).not_to be_nil
      expect(seen.queues).to eq(['io'])
      expect(seen.max_priority).to eq(2)
      expect(seen.read_ahead).to eq(worker.read_ahead)
      # The scope is carried on the reservation, not written to the class.
      expect(globals_during).to eq(globals)
    end

    it 'lets a backend read the effective conditions from the worker' do
      worker = Delayed::Worker.new(:queues => ['cpu'], :min_priority => 5, :read_ahead => 3)
      reservation = worker.reservation_options

      expect(reservation.worker).to equal(worker)
      expect(reservation.queues).to eq(['cpu'])
      expect(reservation.min_priority).to eq(5)
      expect(reservation.read_ahead).to eq(3)
      expect(reservation.max_run_time).to eq(Delayed::Worker.max_run_time)
    end
  end
end
