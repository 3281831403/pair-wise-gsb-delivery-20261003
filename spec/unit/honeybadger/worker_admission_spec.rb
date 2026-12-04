require "honeybadger/worker"
require "honeybadger/config"

describe Honeybadger::Worker do
  let(:config) { Honeybadger::Config.new(logger: NULL_LOGGER, debug: true, backend: "null") }
  let(:instance) { described_class.new(config) }
  let(:notice) { double("Notice", id: "notice-1", to_json: "{}") }

  def stub_start_without_thread
    instance.define_singleton_method(:start) { true }
  end

  describe "#admit" do
    it "returns an accepted result linked to a receipt" do
      result = instance.admit(notice)

      expect(result).to be_accepted
      expect(result.status).to eq(:accepted)
      expect(result.ticket).to eq(1)
      expect(instance.send(:queue)).to be_a(Honeybadger::Worker::AdmissionQueue)
      expect(instance.receipt_for(result)).to be_a(Honeybadger::Worker::AdmissionRecord)

      instance.shutdown
    end

    it "keeps the boolean #push contract" do
      allow(config).to receive(:max_queue_size).and_return(1)
      stub_start_without_thread

      expect(instance.push(notice)).to eq(true)
      expect(instance.push(double("Notice", id: "notice-2"))).to eq(false)
    end

    context "when the data queue is at capacity" do
      before do
        allow(config).to receive(:max_queue_size).and_return(1)
        stub_start_without_thread
        instance.admit(notice)
      end

      it "returns a readable saturation conclusion" do
        result = instance.admit(double("Notice", id: "notice-2"))

        expect(result.status).to eq(:capacity)
        expect(result).to be_saturated
        expect(result.reason).to eq(:queue_full)
        expect(result.details[:limit]).to eq(1)
        expect(result.details[:used]).to eq(1)
        expect(result.message).to match(/max queue size/i)
      end
    end

    context "when the connection is suspended" do
      before { instance.send(:suspend, 300) }

      it "returns :suspended" do
        result = instance.admit(notice)

        expect(result.status).to eq(:suspended)
        expect(result).to be_suspended
      end
    end

    context "when the worker is ending" do
      before { instance.shutdown }

      it "returns :stopping and does not enqueue" do
        result = instance.admit(notice)

        expect(result.status).to eq(:stopping)
        expect(result).to be_stopping
        expect(instance.admission_counts[:stopping]).to eq(1)
      end
    end
  end

  describe "concurrent admission at capacity one" do
    before do
      allow(config).to receive(:max_queue_size).and_return(1)
      stub_start_without_thread
    end

    it "admits exactly one racing push and reports saturation to the other" do
      release = Queue.new
      results = []
      threads = 2.times.map do |index|
        Thread.new do
          release.pop
          results << instance.admit(double("Notice", id: "race-#{index}"))
        end
      end

      sleep(0.05)
      release << true << true
      threads.each { |thread| thread.join(5) }

      expect(results.count(&:accepted?)).to eq(1)
      saturated = results.find(&:capacity_limited?)
      expect(saturated).not_to be_nil
      expect(saturated.message).to match(/max queue/i)
      expect(instance.send(:queue).size).to eq(1)
      expect(instance.admission_counts).to include(accepted: 1, capacity: 1)
    end

    it "rejects a slow pre-check after stop has taken effect" do
      instance.admit(notice)
      release = Queue.new
      late_result = nil
      slow = Thread.new do
        instance.send(:queue).size
        release.pop
        late_result = instance.admit(double("Notice", id: "slow"))
      end

      sleep(0.05)
      instance.shutdown
      release << true
      slow.join(5)

      expect(late_result.status).to eq(:stopping)
      expect(instance.receipt_for(late_result.ticket)).to be_nil
    end
  end

  describe "control sentinels" do
    before do
      allow(config).to receive(:max_queue_size).and_return(1)
      stub_start_without_thread
    end

    it "do not consume data capacity and are excluded from size" do
      queue = instance.send(:queue)
      instance.admit(notice)

      expect { queue.push(:control_marker) }.not_to raise_error
      expect(queue.size).to eq(1)
      expect(queue.weighted_size).to eq(1)
    end

    it "keeps stop reachable when data exactly fills the budget" do
      result = instance.admit(notice)
      instance.shutdown

      expect(result.accepted?).to eq(true)
      expect(instance.admission_events.map(&:status)).to eq([:accepted])
    end
  end

  describe "runtime admission policy updates" do
    before { stub_start_without_thread }

    it "applies a new limit only to later decisions and keeps accepted work committed" do
      instance.admit(notice)
      expect(instance.send(:queue).size).to eq(1)

      instance.update_admission(limit: 0)
      expect(instance.max_queue_size).to eq(0)
      rejected = instance.admit(double("Notice", id: "next"))
      expect(rejected.status).to eq(:capacity)
      expect(instance.send(:queue).size).to eq(1)
      expect(instance.receipt_for(1)).to be_queued

      instance.update_admission(limit: 5)
      results = 4.times.map { |index| instance.admit(double("Notice", id: "bulk-#{index}")) }
      expect(results.all?(&:accepted?)).to eq(true)
      expect(instance.send(:queue).size).to eq(5)
    end

    it "uses updated weights only for the next decision" do
      instance.update_admission(limit: 3, weights: ->(payload) { payload.id == "heavy" ? 3 : 1 })

      heavy = instance.admit(Struct.new(:id).new("heavy"))
      expect(heavy).to be_accepted
      expect(instance.send(:queue).weighted_size).to eq(3)

      light = instance.admit(double("Notice", id: "light"))
      expect(light.status).to eq(:capacity)
      expect(light.details[:reason]).to eq(:weight_budget)
      expect(heavy.record.generation).to eq(1)
    end
  end

  describe "delivery readback" do
    it "settles the accepted receipt with the real backend result after shutdown drains" do
      result = instance.admit(notice)
      instance.shutdown

      receipt = instance.receipt_for(result)
      expect(receipt.outcome).to eq(:delivered)
      expect(receipt.response_code).to eq(:stubbed)
      expect(result.delivery).to eq(:delivered)
      expect(result.delivered?).to eq(true)
    end
  end
end
