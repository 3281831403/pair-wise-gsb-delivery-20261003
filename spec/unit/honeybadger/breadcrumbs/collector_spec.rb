require "honeybadger/breadcrumbs/breadcrumb"
require "honeybadger/breadcrumbs/collector"

describe Honeybadger::Breadcrumbs::Collector do
  let(:buffer) { double("Buffer") }
  let(:config) { Honeybadger::Config.new(api_key: "fake api key", logger: NULL_LOGGER, "breadcrumbs.enabled": true) }
  subject { described_class.new(config, buffer) }

  context "buffer delegation" do
    it "#clear!" do
      expect(buffer).to receive(:clear!)
      subject.clear!
    end

    it "#each" do
      expect(buffer).to receive(:each)
      subject.each
    end
  end

  describe "#add!" do
    it "delegates to " do
      crumb = double("Crumb")
      expect(buffer).to receive(:add!).with(crumb)
      subject.add!(crumb)
    end

    context "breadcrumbs disabled in config" do
      let(:config) { Honeybadger::Config.new(api_key: "fake api key", logger: NULL_LOGGER, "breadcrumbs.enabled": false) }

      it "does not call buffer" do
        crumb = double("Crumb")
        expect(buffer).to_not receive(:add!)
        subject.add!(crumb)
      end
    end
  end

  describe "#<<" do
    it "delegates to add!" do
      expect(subject.method(:<<)).to eq(subject.method(:add!))
    end
  end

  describe "#drop_previous_breadcrumb_if" do
    it "calls drop on buffer if block returns truthy" do
      crumb = double("Crumb")
      expect(subject).to receive(:previous).twice.and_return(crumb)
      expect(buffer).to receive(:drop)
      subject.drop_previous_breadcrumb_if do |c|
        expect(c).to eq(crumb)
        true
      end
    end

    it "does not call drop on buffer if block returns falsey" do
      crumb = double("Crumb")
      expect(subject).to receive(:previous).twice.and_return(crumb)
      expect(buffer).to_not receive(:drop)
      subject.drop_previous_breadcrumb_if { |c| false }
    end

    it "does not call drop on buffer if buffer is empty" do
      expect(subject).to receive(:previous).and_return(nil)
      expect(buffer).to_not receive(:drop)
      subject.drop_previous_breadcrumb_if { |c| true }
    end
  end

  describe "to_h" do
    before do
      allow(subject).to receive(:trail).and_return([])
    end

    it "contains trail summary" do
      trail = [buffer]
      expect(buffer).to receive(:to_h).and_return({test: "buffer"})
      expect(subject).to receive(:trail).and_return(trail)
      expect(subject.to_h).to match(hash_including({trail: [{test: "buffer"}]}))
    end

    it "works with empty trail" do
      expect(subject.to_h).to match(hash_including({trail: []}))
    end

    it "contains enabled flag" do
      expect(subject.to_h).to match(hash_including({enabled: true}))
    end
  end

  describe "#trail" do
    let(:active_breadcrumb) { instance_double(Honeybadger::Breadcrumbs::Breadcrumb, active?: true) }
    let(:buffer) {
      [
        instance_double(Honeybadger::Breadcrumbs::Breadcrumb, active?: false),
        active_breadcrumb
      ]
    }

    it "only returns active breadcrumbs" do
      expect(subject.trail.length).to eq(1)
      expect(subject.trail.first).to eq(active_breadcrumb)
    end
  end

  describe "read points" do
    def crumb(message)
      Honeybadger::Breadcrumbs::Breadcrumb.new(message: message)
    end

    let(:collector) do
      described_class.new(
        config,
        Honeybadger::Breadcrumbs::RingBuffer.new(2, &described_class::DEFAULT_SNAPSHOT)
      )
    end

    it "lets an old read point keep A/B while the live window shows C/D" do
      a = crumb("A")
      b = crumb("B")
      collector.add!(a)
      collector.add!(b)
      point = collector.read_point

      b.ignore!
      collector.add!(crumb("C"))
      collector.add!(crumb("D"))

      expect(collector.to_a.map(&:message)).to eq(["C", "D"])

      snapshot = collector.read(point)
      expect(snapshot.map(&:message)).to eq(["A", "B", "C", "D"])
      expect(snapshot.find { |item| item.message == "B" }).to be_active
      expect(b).to_not be_active
      expect(point.gap?).to be(true)
      expect(point.reset?).to be(false)
    end

    it "treats clear as a separate generation" do
      collector.add!(crumb("A"))
      point = collector.read_point

      collector.clear!

      expect(point.reset?).to be(true)
      expect(collector.read(point)).to eq([])
    end

    it "does not copy the whole buffer per consumer" do
      collector.add!(crumb("A"))
      point = collector.read_point

      expect(point).to be_a(Honeybadger::Breadcrumbs::Cursor)
      expect(collector.read(point).map(&:message)).to eq(["A"])
    end
  end
end
