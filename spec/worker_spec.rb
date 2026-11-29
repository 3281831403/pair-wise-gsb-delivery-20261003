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
      worker = Delayed::Worker.new
      expect(Delayed::Job).to receive(:find_available).with(anything, 5, anything, worker).and_return([])
      Delayed::Job.reserve(worker)
    end

    it 'reads a configurable number of jobs' do
      Delayed::Worker.read_ahead = 15
      worker = Delayed::Worker.new
      expect(Delayed::Job).to receive(:find_available).with(anything, Delayed::Worker.read_ahead, anything, worker).and_return([])
      Delayed::Job.reserve(worker)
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

  describe 'per-worker settings' do
    def enqueue_job(queue, priority)
      Delayed::Job.enqueue(RecordingJob.new("#{queue}:#{priority}"),
                           :queue => queue, :priority => priority)
    end

    before do
      Delayed::Worker.min_priority = nil
      Delayed::Worker.max_priority = nil
      Delayed::Worker.queues = []
      Delayed::Job.delete_all
      RecordingJob.ran.clear

      # Jobs for worker A: queue io, priority <= 2
      enqueue_job('io', 1)
      enqueue_job('io', 2)
      enqueue_job('io', 3)   # too high a priority for A
      # Jobs for worker B: queue cpu, priority >= 5
      enqueue_job('cpu', 5)
      enqueue_job('cpu', 7)
      enqueue_job('cpu', 4)   # too low a priority for B
      # Unrelated queue neither worker should touch
      enqueue_job('net', 1)
    end

    after do
      Delayed::Job.delete_all
    end

    shared_examples_for 'two workers with independent queue and priority settings' do
      it 'only runs qualifying io jobs on worker A and cpu jobs on worker B' do
        worker_a.work_off(1)
        expect(RecordingJob.ran).to eq(['io:1'])

        worker_b.work_off(1)
        expect(RecordingJob.ran).to eq(['io:1', 'cpu:5'])

        worker_a.work_off(1)
        expect(RecordingJob.ran).to eq(['io:1', 'cpu:5', 'io:2'])

        worker_b.work_off(1)
        expect(RecordingJob.ran).to eq(['io:1', 'cpu:5', 'io:2', 'cpu:7'])

        # Neither worker has any further eligible job
        expect(worker_a.work_off(1)).to eq([0, 0])
        expect(worker_b.work_off(1)).to eq([0, 0])
        expect(RecordingJob.ran).not_to include('io:3', 'cpu:4', 'net:1')
      end

      it 'does not mutate the global worker configuration' do
        expect(Delayed::Worker.queues).to eq([])
        expect(Delayed::Worker.min_priority).to be_nil
        expect(Delayed::Worker.max_priority).to be_nil
      end
    end

    context 'when worker A is created before worker B' do
      let(:worker_a) do
        Delayed::Worker.new(:queues => ['io'], :max_priority => 2)
      end
      let(:worker_b) do
        Delayed::Worker.new(:queues => ['cpu'], :min_priority => 5)
      end

      it_behaves_like 'two workers with independent queue and priority settings'
    end

    context 'when worker B is created before worker A' do
      let(:worker_b) do
        Delayed::Worker.new(:queues => ['cpu'], :min_priority => 5)
      end
      let(:worker_a) do
        Delayed::Worker.new(:queues => ['io'], :max_priority => 2)
      end

      it_behaves_like 'two workers with independent queue and priority settings'
    end

    it 'falls back to the global configuration for settings not given to the instance' do
      Delayed::Worker.read_ahead = 11
      Delayed::Worker.sleep_delay = 42
      Delayed::Worker.exit_on_complete = true
      Delayed::Worker.min_priority = 3
      Delayed::Worker.max_priority = 9
      Delayed::Worker.queues = ['shared']

      worker = Delayed::Worker.new(:queues => ['io'])

      expect(worker.queues).to eq(['io'])
      expect(worker.read_ahead).to eq(11)
      expect(worker.sleep_delay).to eq(42)
      expect(worker.exit_on_complete).to eq(true)
      expect(worker.min_priority).to eq(3)
      expect(worker.max_priority).to eq(9)
    end

    it 'lets an instance setting override the global configuration' do
      Delayed::Worker.read_ahead = 11
      worker = Delayed::Worker.new(:read_ahead => 3)
      expect(worker.read_ahead).to eq(3)
      expect(Delayed::Worker.read_ahead).to eq(11)
    end

    it 'keeps the backend priority ordering within a worker' do
      Delayed::Job.delete_all
      [2, 0, 1].each { |priority| enqueue_job('io', priority) }

      worker = Delayed::Worker.new(:queues => ['io'], :max_priority => 2)
      worker.work_off(3)

      expect(RecordingJob.ran).to eq(['io:0', 'io:1', 'io:2'])
    end
  end
end
