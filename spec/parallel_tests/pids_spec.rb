# frozen_string_literal: true
require 'spec_helper'

RSpec.describe ParallelTests::Pids do
  let(:file_path) { File.join(Dir.mktmpdir('pids'), 'pids.jsonl') }
  subject { described_class.new(file_path) }

  def events
    File.read(file_path).lines.map { |line| JSON.parse(line) }
  end

  before do
    subject.send(:clear)
    subject.add(123)
    subject.add(456)
  end

  describe '#add' do
    specify do
      subject.add(789)
      expect(subject.all).to eq([123, 456, 789])
    end

    it 'records a distinct token and sequence for every real addition' do
      first = subject.add(101)
      second = subject.add(101)

      expect(first['token']).not_to eq(second['token'])
      expect(events.map { |event| event['seq'] }).to eq((1..4).to_a)
      expect(subject.all).to eq([123, 456, 101, 101])
    end

    it 'keeps additions made by independent writers instead of overwriting them' do
      another = described_class.new(file_path)
      another.add(203)
      subject.add(101)

      expect(described_class.new(file_path).all).to eq([123, 456, 203, 101])
    end
  end

  describe '#delete' do
    specify do
      subject.add(101)
      subject.delete(123)
      expect(subject.all).to eq([456, 101])
    end

    it 'returns true only when a registration was really removed' do
      expect(subject.delete(123)).to eq(true)
      expect(subject.delete(123)).to eq(false)
    end

    it 'does not write or occupy a slot for an unregistered pid' do
      before = File.read(file_path)

      expect(described_class.new(file_path).delete(999)).to eq(false)
      expect(File.read(file_path)).to eq(before)
      expect(subject.all).to eq([123, 456])
    end

    it 'references the exact old-generation token so a reused pid stays discoverable' do
      old_writer = described_class.new(file_path)
      other_writer = described_class.new(file_path)
      old_registration = old_writer.add(101)
      other_writer.add(203)

      expect(old_writer.delete(101)).to eq(true)
      new_writer = described_class.new(file_path)
      new_registration = new_writer.add(101)

      expect(new_registration['token']).not_to eq(old_registration['token'])
      expect(described_class.new(file_path).all).to eq([123, 456, 203, 101])

      expect(old_writer.delete(101)).to eq(false)
      expect(described_class.new(file_path).all).to eq([123, 456, 203, 101])

      delete_event = events.reverse.detect { |event| event['op'] == 'delete' }
      expect(delete_event['ref']).to eq(old_registration['token'])
      expect(delete_event['pid']).to eq(101)
    end

    it 'removes only the generation identified by an explicit token' do
      owner = described_class.new(file_path)
      first = owner.add(101)
      second = owner.add(101)
      stranger = described_class.new(file_path)

      expect(stranger.delete(101, token: first['token'])).to eq(true)
      expect(described_class.new(file_path).all).to eq([123, 456, 101])
      expect(described_class.new(file_path).delete(101, token: first['token'])).to eq(false)
      expect(described_class.new(file_path).delete(101, token: second['token'])).to eq(true)
      expect(described_class.new(file_path).all).to eq([123, 456])
    end
  end

  describe '#count' do
    specify { expect(subject.count).to eq(2) }
  end

  describe '#all' do
    specify { expect(subject.all).to eq([123, 456]) }
  end

  describe '#registrations' do
    it 'exposes token, pid and sequence for each active identity' do
      registrations = subject.registrations

      expect(registrations.map(&:pid)).to eq([123, 456])
      expect(registrations.map(&:token).all?(&:itself)).to eq(true)
      expect(registrations.map(&:seq)).to eq([1, 2])
    end
  end

  describe 'interrupted writes' do
    it 'falls back to the last verifiable roster instead of reporting a full exit' do
      subject.add(789)
      good_contents = File.read(file_path)
      File.write(file_path, "#{good_contents}{\"seq\":4,\"op\":\"add\",\"pid\":404,\"tok")

      recovered = described_class.new(file_path)
      expect(recovered.all).to eq([123, 456, 789])
      expect(recovered.count).to eq(3)

      recovered.add(404)
      healed_lines = File.read(file_path).lines
      valid_lines = healed_lines.reject { |line| line.strip.empty? }.select do |line|
        JSON.parse(line)
      rescue JSON::ParserError
        nil
      end
      expect(valid_lines.all? { |line| JSON.parse(line).is_a?(Hash) }).to eq(true)
      expect(described_class.new(file_path).all).to eq([123, 456, 789, 404])
    end

    it 'ignores an invalid line in the middle while keeping later valid events' do
      valid = events
      File.write(file_path, "#{JSON.generate(valid.first)}\nnot-json\n#{JSON.generate(valid.last)}\n")

      expect(described_class.new(file_path).all).to eq([123, 456])
    end
  end

  describe 'stale in-memory instances' do
    it 'cannot write an older cached roster back over two newer legal updates' do
      stale = described_class.new(file_path)
      stale.add(1)
      fresh = described_class.new(file_path)
      fresh.add(2)
      fresh.add(3)
      stale.add(4)

      expect(described_class.new(file_path).all).to eq([123, 456, 1, 2, 3, 4])
      expect(events.count { |event| event['op'] == 'add' }).to eq(6)
    end
  end

  describe 'legacy pid list format' do
    it 'still reads the old json array and migrates it on the next write' do
      File.write(file_path, [123, 456].to_json)
      legacy = described_class.new(file_path)

      expect(legacy.all).to eq([123, 456])

      legacy.add(789)
      expect(File.read(file_path).lines.all? { |line| JSON.parse(line).is_a?(Hash) }).to eq(true)
      expect(described_class.new(file_path).all).to eq([123, 456, 789])
    end
  end

  describe 'cross-writer compatibility' do
    it 'lets a writer that never owned a pid revoke the current generation token-lessly' do
      owner = described_class.new(file_path)
      owner.add(303)
      unrelated = described_class.new(file_path)

      expect(unrelated.delete(303)).to eq(true)
      expect(described_class.new(file_path).all).to eq([123, 456])
      expect(unrelated.delete(303)).to eq(false)
    end

    it 'serializes writers through an inter-process lock without interleaved events' do
      isolated_path = File.join(Dir.mktmpdir('pids-lock'), 'pids.jsonl')
      File.write(isolated_path, '')
      writers = Array.new(4) { described_class.new(isolated_path) }
      threads = writers.each_with_index.map do |writer, writer_index|
        Thread.new do
          10.times do |index|
            pid = writer_index * 100 + index
            writer.add(pid)
            writer.delete(pid) if index.even?
          end
        end
      end
      threads.each(&:join)

      persisted = File.read(isolated_path).lines.map { |line| JSON.parse(line) }
      expect(persisted.size).to eq(60)
      expect(persisted.map { |event| event['seq'] }).to eq((1..60).to_a)
      expect(persisted.map { |event| event['token'] }.uniq.size).to eq(persisted.size)
    end
  end
end
