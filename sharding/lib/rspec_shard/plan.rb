require 'json'
require 'time'

module RSpecShard
  # The archive produced by the producer. It is fully self-describing so a later
  # process can replay a shard without re-reading the timing data.
  class Plan
    SCHEMA_VERSION = 1

    attr_reader :shard_count, :shards, :filter_fingerprint, :generated_by

    def initialize(shard_count:, shards:, filter_fingerprint:, generated_by:)
      @shard_count = shard_count
      @shards = shards
      @filter_fingerprint = filter_fingerprint
      @generated_by = generated_by
    end

    def self.build(shards, shard_count:, filter_fingerprint:, args:)
      new(
        shard_count: shard_count,
        shards: shards,
        filter_fingerprint: filter_fingerprint,
        generated_by: {
          'schema_version' => SCHEMA_VERSION,
          'generator_args' => args,
          'generated_at' => Time.now.utc.iso8601
        }
      )
    end

    def to_h
      {
        'schema_version' => SCHEMA_VERSION,
        'shard_count' => shard_count,
        'filter_fingerprint' => filter_fingerprint,
        'generated_by' => generated_by,
        'shards' => shards.map(&:to_h)
      }
    end

    def write(path)
      File.write(path, JSON.pretty_generate(to_h))
      path
    end

    def self.read(path)
      data = JSON.parse(File.read(path))
      from_h(data)
    end

    def self.from_h(data)
      shards = data['shards'].map do |shard_hash|
        shard = Shard.new(shard_hash['index'])
        shard_hash['groups'].each do |group_hash|
          shard.add(Candidate.from_h(group_hash))
        end
        shard
      end

      new(
        shard_count: data['shard_count'],
        shards: shards,
        filter_fingerprint: data['filter_fingerprint'],
        generated_by: data['generated_by']
      )
    end

    def shard(index)
      @shards.find { |shard| shard.index == index } ||
        raise(ArgumentError, "Plan has no shard #{index} (have 0...#{@shard_count - 1})")
    end

    def planned_group_ids
      @shards.flat_map(&:group_ids).sort
    end

    def planned_example_ids
      @shards.flat_map { |shard| shard.candidates.flat_map(&:example_ids) }.sort
    end
  end
end
