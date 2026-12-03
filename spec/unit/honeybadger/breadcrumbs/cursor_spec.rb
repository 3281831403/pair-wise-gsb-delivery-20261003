require "honeybadger/breadcrumbs/ring_buffer"
require "honeybadger/breadcrumbs/cursor"

describe Honeybadger::Breadcrumbs::Cursor do
  let(:buffer) { Honeybadger::Breadcrumbs::RingBuffer.new(2) }

  before do
    buffer.add!(:a)
    buffer.add!(:b)
  end

  subject(:point) { buffer.read_point }

  before { point }

  describe "#status" do
    it "is current while the starting position stays in the window" do
      expect(point.status).to eq(described_class::CURRENT)
      expect(point.gap?).to be(false)
      expect(point.reset?).to be(false)
    end

    it "reports a gap when head eviction scrolls past the start" do
      buffer.add!(:c)
      buffer.add!(:d)

      expect(point.status).to eq(described_class::GAP)
      expect(point.gap?).to be(true)
      expect(point.reset?).to be(false)
    end

    it "treats clear as a new generation rather than a gap" do
      buffer.clear!

      expect(point.status).to eq(described_class::RESET)
      expect(point.reset?).to be(true)
      expect(point.gap?).to be(false)
    end
  end

  describe "#read" do
    it "reconstructs entries reachable from the fixed read point" do
      buffer.add!(:c)
      buffer.add!(:d)

      expect(point.read).to eq([:a, :b, :c, :d])
    end

    it "returns an empty array once the generation was reset" do
      buffer.clear!

      expect(point.read).to eq([])
    end
  end

  describe "#release" do
    it "marks the cursor as released and stops it pinning entries" do
      point.release

      expect(point.released?).to be(true)
      expect(point.reset?).to be(true)
      expect(buffer.read_cursor(point)).to eq([])
    end

    it "is idempotent" do
      point.release
      expect { point.release }.not_to raise_error
    end
  end
end
