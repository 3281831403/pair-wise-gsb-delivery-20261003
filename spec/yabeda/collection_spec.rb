# frozen_string_literal: true

# Adapter that can be instructed to fail debug histogram writes for specific collector locations
class ControllableAdapter < Yabeda::BaseAdapter
  attr_reader :gauge_sets, :histograms

  def initialize
    super
    @gauge_sets = []
    @histograms = []
    @failing_locations = []
  end

  def fail_debug_at!(location)
    @failing_locations << location
  end

  def register_gauge!(_metric); end
  def register_counter!(_metric); end
  def register_histogram!(_metric); end
  def register_summary!(_metric); end
  def perform_counter_increment!(_counter, _tags, _by); end
  def perform_summary_observe!(_summary, _tags, _value); end

  def perform_gauge_set!(gauge, tags, value)
    @gauge_sets << [gauge.name, tags, value]
  end

  def perform_histogram_measure!(histogram, tags, value)
    if histogram.name == :collect_duration && @failing_locations.include?(tags[:location])
      raise "debug reporter boom at #{tags[:location]}"
    end

    @histograms << [histogram.name, tags, value]
  end
end

RSpec.describe Yabeda, "#collect!" do
  subject(:collect!) { described_class.collect!(continue_on_error: continue_on_error) }

  let(:continue_on_error) { true }
  let(:adapter) { ControllableAdapter.new }
  let(:trigger_order) { [] }

  before do
    described_class.reset!
    described_class.register_adapter(:controlled, adapter)
    described_class.configure do
      group :app do
        gauge :a_metric
        gauge :b_metric
        gauge :c_metric
      end
    end
  end

  after do
    described_class.reset!
    described_class.config.debug = false
  end

  context "with a failing collector A, a succeeding B that registers C, and a healthy D" do
    let(:collector_c) do
      proc do
        trigger_order << :c
        described_class.app.c_metric.set({}, 9)
      end
    end
    let(:c_registration) { proc { collector_c.call } }
    let(:collector_a) do
      proc do
        trigger_order << :a
        described_class.app.a_metric.set({}, 100)
        raise IOError, "disk on fire"
      end
    end
    let(:collector_b) do
      proc do
        trigger_order << :b
        described_class.app.b_metric.set({}, 7)
        described_class.collect(&c_registration) unless described_class.collectors.include?(c_registration)
      end
    end
    let(:collector_d) { proc { trigger_order << :d } }

    before do
      described_class.collect(&collector_a)
      described_class.collect(&collector_b)
      described_class.collect(&collector_d)
      described_class.configure!
    end

    it "returns a traceable run report with a unique id and name" do
      run = collect!
      expect(run).to be_a(Yabeda::CollectionRun)
      expect(run).to have_attributes(id: 1, name: "collect-1")
    end

    it "snapshots only the collectors that entered this run" do
      run = collect!
      expect(run.snapshot).to eq([collector_a, collector_b, collector_d])
      expect(run.results.size).to eq(3)
    end

    it "keeps running after A and records the real trigger order" do
      collect!
      expect(trigger_order).to eq(%i[a b d])
    end

    it "marks A as failed without pretending success and keeps the original IOError" do
      result = collect!.result_for(collector_a)
      expect(result).to have_attributes(status: :failed, error: an_instance_of(IOError))
      expect(result.error.message).to eq("disk on fire")
      expect(result).not_to be_completed
    end

    it "does not erase the metric A already sent to the adapter" do
      collect!
      expect(adapter.gauge_sets).to include([:a_metric, {}, 100])
    end

    it "keeps B and D as completed with their data in the adapter" do
      run = collect!
      expect(run.result_for(collector_b)).to be_completed
      expect(run.result_for(collector_d)).to be_completed
      expect(adapter.gauge_sets).to include([:b_metric, {}, 7])
    end

    it "exposes the original error and reports the run as not successful" do
      run = collect!
      expect(run.errors.map(&:class)).to eq([IOError])
      expect(run).to be_failed
      expect(run).not_to be_success
    end

    it "does not fabricate a result for C before it enters a run" do
      run = collect!
      expect(run.result_for(c_registration)).to be_nil
      expect(run.skipped).to be_empty
    end

    it "makes C visible only in the next round and keeps the two reports separate" do
      first_run = described_class.collect!(continue_on_error: true)
      trigger_order.clear
      second_run = described_class.collect!(continue_on_error: true)

      expect(trigger_order).to eq(%i[a b d c])
      expect(second_run.snapshot).to eq([collector_a, collector_b, collector_d, c_registration])
      expect(second_run.result_for(c_registration)).to be_completed
      expect(first_run.snapshot.size).to eq(3)
      expect(first_run.results).not_to equal(second_run.results)
    end
  end

  context "in strict mode (default)" do
    let(:continue_on_error) { false }

    let(:failing) do
      proc do
        trigger_order << :failing
        raise IOError, "strict boom"
      end
    end
    let(:never_run) { proc { trigger_order << :never } }

    before do
      described_class.collect(&failing)
      described_class.collect(&never_run)
      described_class.configure!
    end

    it "stops in place and raises CollectorError keeping the original error as cause" do
      expect { collect! }.to raise_error(Yabeda::CollectorError) do |error|
        expect(error.cause).to be_an(IOError)
        expect(error.source_location).to eq(failing.source_location)
      end
      expect(trigger_order).to eq([:failing])
    end

    it "leaves a traceable report where unexecuted collectors are skipped, not completed" do
      expect { described_class.collect!(continue_on_error: false) }.to raise_error(Yabeda::CollectorError) do |error|
        run = error.run
        expect(run.snapshot).to eq([failing, never_run])
        expect(run).to be_stopped_early
        expect(run.result_for(failing)).to be_failed
        expect(run.result_for(never_run)).to be_skipped
      end
      expect(trigger_order).to eq([:failing])
    end
  end

  context "in debug mode when the reporter itself fails" do
    let(:healthy) { proc { trigger_order << :healthy } }
    let(:debug_boom) { proc { trigger_order << :debug_boom } }
    let(:failing) do
      proc do
        trigger_order << :failing
        raise IOError, "real io error"
      end
    end

    before do
      described_class.debug!
      described_class.configure { group(:dbg) { gauge :x } }
      described_class.collect(&healthy)
      described_class.collect(&debug_boom)
      described_class.collect(&failing)
      described_class.configure!
      adapter.fail_debug_at!(debug_boom.source_location.join(":"))
    end

    it "runs every collector and separates debug errors from real collector errors" do
      run = described_class.collect!(continue_on_error: true)

      expect(trigger_order).to eq(%i[healthy debug_boom failing])
      expect(run.result_for(debug_boom)).to have_attributes(status: :completed, error: nil)
      expect(run.result_for(debug_boom).debug_error).to be_a(RuntimeError)
      expect(run.result_for(failing).error).to be_a(IOError)
      expect(run.failures.map(&:collector)).to eq([failing])
      expect(run.debug_errors.map(&:class)).to eq([RuntimeError])
    end

    it "still records timing for the healthy collector" do
      run = described_class.collect!(continue_on_error: true)
      expect(run.result_for(healthy).duration).to be_a(Float)
    end
  end

  context "in debug strict mode when only the reporter fails" do
    let(:only_boom) { proc { :ok } }

    before do
      described_class.debug!
      described_class.configure { group(:dbg_only) { gauge :x } }
      described_class.collect(&only_boom)
      described_class.configure!
      adapter.fail_debug_at!(only_boom.source_location.join(":"))
    end

    it "raises DebugReportError keeping the reporter exception as cause" do
      expect { described_class.collect! }.to raise_error(Yabeda::DebugReportError) do |error|
        expect(error.cause).to be_a(RuntimeError)
        expect(error.run.result_for(only_boom)).to be_completed
      end
    end
  end

  context "with parallel independent observations" do
    it "gives each collect call its own traceable report without mixing results" do
      described_class.configure { group(:par) { gauge :shared } }
      collectors = Array.new(4) do |i|
        registration = proc { described_class.par.shared.set({ index: i }, i) }
        described_class.collect(&registration)
        registration
      end
      described_class.configure!

      ready = Queue.new
      start_barrier = Queue.new
      runs = Array.new(2) do
        Thread.new do
          ready.push(:ready)
          start_barrier.pop
          described_class.collect!(continue_on_error: true)
        end
      end
      2.times { ready.pop }
      2.times { start_barrier.push(:go) }
      first_run, second_run = runs.map(&:value)

      expect(first_run.id).not_to eq(second_run.id)
      expect(first_run.name).not_to eq(second_run.name)
      expect(first_run.snapshot).to eq(collectors)
      expect(second_run.snapshot).to eq(collectors)
      expect(first_run.results).not_to eql(second_run.results)
      expect(first_run).to be_success
      expect(second_run).to be_success
    end
  end
end
