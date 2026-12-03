require "honeybadger/breadcrumbs/ring_buffer"

describe Honeybadger::Breadcrumbs::RingBuffer do
  describe "#add" do
    it "adds items" do
      subject.add!(:a)
      expect(subject.buffer).to eq([:a])
    end

    it "shifts when size limit is hit" do
      buffer = described_class.new(2)
      buffer.add!(:a)
      buffer.add!(:b)
      buffer.add!(:c)

      expect(buffer.buffer).to eq([:b, :c])
    end
  end

  describe "#clear" do
    it "clears data" do
      subject.add!(:a)
      subject.clear!
      expect(subject.buffer).to be_empty
    end
  end

  describe "#each" do
    it "enumerates over buffer" do
      subject.add!(:a)
      subject.add!(:b)
      expect(subject.reduce([]) { |m, v| m << v }).to eq([:a, :b])
    end
  end

  describe "#drop" do
    it "removes the last inserted item" do
      subject.add!(:a)
      subject.add!(:b)
      subject.drop
      expect(subject.buffer).to eq([:a])
    end
  end

  describe "#previous" do
    it "returns the last inserted item" do
      subject.add!(:a)
      subject.add!(:b)
      expect(subject.previous).to eq(:b)
    end
  end

  describe "read points" do
    it "exposes a monotonic generation and sequence" do
      expect(subject.generation).to eq(1)
      subject.add!(:a)
      expect(subject.sequence).to eq(1)
    end

    it "bumps the generation on clear but not on head eviction" do
      buffer = described_class.new(2)
      buffer.add!(:a)
      buffer.add!(:b)
      generation = buffer.generation

      buffer.add!(:c)
      expect(buffer.generation).to eq(generation)

      buffer.clear!
      expect(buffer.generation).to eq(generation + 1)
    end

    it "keeps scrolled entries reachable through an older read point" do
      buffer = described_class.new(2)
      buffer.add!(:a)
      buffer.add!(:b)
      point = buffer.read_point

      buffer.add!(:c)
      buffer.add!(:d)

      expect(buffer.to_a).to eq([:c, :d])
      expect(buffer.read_cursor(point)).to eq([:a, :b, :c, :d])
    end

    it "snapshots entries through the supplied block without extra copies" do
      buffer = described_class.new(2) { |item| [:snapshot, item] }
      buffer.add!(:a)
      point = buffer.read_point
      buffer.add!(:b)
      buffer.add!(:c)

      expect(buffer.read_cursor(point)).to eq([[:snapshot, :a], [:snapshot, :b], [:snapshot, :c]])
    end

    it "does not retain archived entries without a live read point" do
      buffer = described_class.new(1)
      3.times { |index| buffer.add!(index) }

      expect(buffer.instance_variable_get(:@archive)).to be_empty
    end

    it "reclaims archived entries once the read point is released" do
      buffer = described_class.new(1)
      buffer.add!(:a)
      point = buffer.read_point
      buffer.add!(:b)

      expect(buffer.instance_variable_get(:@archive)).not_to be_empty

      point.release
      expect(buffer.instance_variable_get(:@archive)).to be_empty
    end

    it "keeps entries pinned by one reader when another reader is released" do
      buffer = described_class.new(1)
      buffer.add!(:a)
      keeper = buffer.read_point
      buffer.add!(:b)
      other = buffer.read_point
      other.release
      buffer.add!(:c)

      expect(buffer.read_cursor(keeper)).to eq([:a, :b, :c])
    end

    it "does not let a newer read point overwrite an older cursor's snapshot" do
      buffer = described_class.new(2) { |item| [:snap, item] }
      buffer.add!(:a)
      buffer.add!(:b)
      first = buffer.read_point
      buffer.add!(:c)
      second = buffer.read_point

      expect(buffer.read_cursor(first)).to eq([[:snap, :a], [:snap, :b], [:snap, :c]])
      expect(buffer.read_cursor(second)).to eq([[:snap, :b], [:snap, :c]])
    end

    it "invalidates outstanding read points on clear" do
      buffer = described_class.new(2)
      buffer.add!(:a)
      point = buffer.read_point
      buffer.clear!

      expect(point.reset?).to be(true)
      expect(buffer.read_cursor(point)).to eq([])

      buffer.add!(:b)
      expect(buffer.instance_variable_get(:@archive)).to be_empty
    end
  end
end
