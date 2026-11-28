require 'spec_helper'

describe Datadog::Statsd::FlushReceipt do
  subject(:receipt) { described_class.new }

  it 'starts with every counter at zero' do
    expect(receipt.packets_sent).to eq 0
    expect(receipt.packets_dropped_writer).to eq 0
    expect(receipt.packets_dropped_queue).to eq 0
    expect(receipt.bytes_sent).to eq 0
    expect(receipt.bytes_dropped_writer).to eq 0
    expect(receipt.bytes_dropped_queue).to eq 0
    expect(receipt).to be_empty
  end

  describe '#record_write' do
    it 'counts a packet accepted by the operating system as sent' do
      receipt.record_write(true, 42)
      receipt.record_write(true, 8)

      expect(receipt.packets_sent).to eq 2
      expect(receipt.bytes_sent).to eq 50
      expect(receipt.packets_dropped_writer).to eq 0
    end

    it 'counts a failed socket write as a writer drop' do
      receipt.record_write(false, 42)

      expect(receipt.packets_dropped_writer).to eq 1
      expect(receipt.bytes_dropped_writer).to eq 42
      expect(receipt.packets_sent).to eq 0
    end

    it 'keeps acceptances and write failures independently visible' do
      receipt.record_write(true, 10)
      receipt.record_write(false, 20)

      expect(receipt.packets_sent).to eq 1
      expect(receipt.bytes_sent).to eq 10
      expect(receipt.packets_dropped_writer).to eq 1
      expect(receipt.bytes_dropped_writer).to eq 20
    end
  end

  describe '#record_queue_drop' do
    it 'counts messages rejected before any system call' do
      receipt.record_queue_drop(7)
      receipt.record_queue_drop(3)

      expect(receipt.packets_dropped_queue).to eq 2
      expect(receipt.bytes_dropped_queue).to eq 10
    end

    it 'stays separate from writer outcomes' do
      receipt.record_write(true, 5)
      receipt.record_write(false, 6)
      receipt.record_queue_drop(7)

      expect(receipt.packets_sent).to eq 1
      expect(receipt.packets_dropped_writer).to eq 1
      expect(receipt.packets_dropped_queue).to eq 1
      expect(receipt.packets_total).to eq 3
    end
  end

  describe '#snapshot_and_reset' do
    it 'returns an independent copy and clears the ledger' do
      receipt.record_write(true, 10)
      receipt.record_write(false, 20)
      receipt.record_queue_drop(30)

      snapshot = receipt.snapshot_and_reset

      expect(snapshot.packets_sent).to eq 1
      expect(snapshot.packets_dropped_writer).to eq 1
      expect(snapshot.packets_dropped_queue).to eq 1

      expect(receipt.packets_sent).to eq 0
      expect(receipt.packets_dropped_writer).to eq 0
      expect(receipt.packets_dropped_queue).to eq 0
      expect(receipt).to be_empty
    end

    it 'insulates a handed back snapshot from later outcomes' do
      receipt.record_write(true, 10)
      snapshot = receipt.snapshot_and_reset

      # work recorded after the snapshot was taken must not leak into it
      receipt.record_write(true, 99)
      receipt.record_queue_drop(99)

      expect(snapshot.packets_sent).to eq 1
      expect(snapshot.bytes_sent).to eq 10
      expect(snapshot.packets_dropped_queue).to eq 0
    end
  end

  describe '#merge!' do
    it 'adds the counters of another receipt' do
      receipt.record_write(true, 5)
      other = described_class.new
      other.record_write(false, 6)
      other.record_queue_drop(7)

      receipt.merge!(other)

      expect(receipt.to_h).to eq(
        packets_sent: 1,
        bytes_sent: 5,
        packets_dropped_writer: 1,
        bytes_dropped_writer: 6,
        packets_dropped_queue: 1,
        bytes_dropped_queue: 7,
      )
    end
  end
end
