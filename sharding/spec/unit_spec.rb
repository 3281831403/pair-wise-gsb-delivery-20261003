require 'rspec_shard'

module RSpecShard
  RSpec.describe PlanBuilder do
    # Lightweight stand-in for an RSpec top-level group exposing only the
    # surface the planner consumes.
    let(:fake_example) { Struct.new(:id) }

    def group(id, example_ids, line: 1)
      examples = example_ids.map { |example_id| fake_example.new(example_id) }
      metadata = { file_path: "./spec/#{id}.rb", line_number: line }
      double(
        id: "./spec/#{id}.rb[1]",
        top_level_description: id.upcase,
        metadata: metadata,
        descendant_filtered_examples: examples
      )
    end

    def timing_for(map)
      Timing.new(map)
    end

    it 'never splits a top-level group across shards' do
      groups = [group('a', %w[a[1:1] a[1:2]])]
      shards = described_class.build(groups, shard_count: 2, timing: timing_for({}))

      expect(shards.flat_map(&:group_ids).tally.values).to eq([1])
      expect(shards.map { |shard| shard.candidates.size }).to contain_exactly(1, 0)
    end

    it 'balances by measured weight using deterministic LPT placement' do
      groups = [
        group('a', %w[a1 a2]),
        group('b', %w[b1]),
        group('c', %w[c1])
      ]
      timing = timing_for('a1' => 5.0, 'a2' => 5.0, 'b1' => 6.0, 'c1' => 4.0)

      shards = described_class.build(groups, shard_count: 2, timing: timing)
      expect(shards.map(&:total_weight)).to eq([10.0, 10.0])
      expect(shards.first.group_ids).to eq(['./spec/a.rb[1]'])
    end

    it 'is independent of input order' do
      timing = timing_for('a1' => 5.0, 'a2' => 5.0, 'b1' => 6.0, 'c1' => 4.0)
      ascending = [group('a', %w[a1 a2]), group('b', %w[b1]), group('c', %w[c1])]
      descending = ascending.reverse

      partition = lambda do |groups|
        described_class.build(groups, shard_count: 2, timing: timing).
                       map { |shard| shard.group_ids.sort }
      end

      expect(partition.call(ascending)).to eq(partition.call(descending))
    end

    it 'uses a default estimate for groups with no recorded timing' do
      groups = [group('c', %w[c1 c2])]
      shards = described_class.build(groups, shard_count: 1, timing: timing_for({}))

      candidate = shards.first.candidates.first
      expect(candidate.estimated).to be(true)
      expect(candidate.weight).to eq(2 * Timing::DEFAULT_EXAMPLE_ESTIMATE)
    end

    it 'marks measured groups as non-estimated' do
      groups = [group('b', %w[b1])]
      shards = described_class.build(groups, shard_count: 1, timing: timing_for('b1' => 6.0))

      expect(shards.first.candidates.first.estimated).to be(false)
    end
  end

  RSpec.describe Timing do
    it 'reads an RSpec JSON formatter report' do
      path = File.join(__dir__, '..', 'work', 'timing_full.json')
      timing = described_class.load(path)
      expect(timing.weight_for(['./spec/b_spec.rb[1:1]'])).to eq(6.0)
    end

    it 'returns nil weight when none of the examples have history' do
      timing = described_class.new('known' => 3.0)
      expect(timing.weight_for(['unknown'])).to be_nil
    end

    it 'sums only the known example times' do
      timing = described_class.new('a' => 2.0, 'b' => 3.0)
      expect(timing.weight_for(%w[a b c])).to eq(5.0)
    end
  end

  RSpec.describe Verifier do
    def candidate(id, example_ids)
      Candidate.new(
        id: id, description: id, file_path: id, line_number: 1,
        example_ids: example_ids, weight: 1.0, estimated: false
      )
    end

    def plan_with(groups_by_shard)
      shards = groups_by_shard.each_with_index.map do |groups, index|
        shard = Shard.new(index)
        groups.each { |candidate_group| shard.add(candidate_group) }
        shard
      end
      Plan.new(
        shard_count: shards.size, shards: shards,
        filter_fingerprint: { 'inclusions' => '{}', 'exclusions' => '{}' },
        generated_by: {}
      )
    end

    # Minimal live group duck type: Collector.live_inventory only needs #id and
    # #descendant_filtered_examples (which respond to #id).
    def live_group(id, example_ids)
      examples = example_ids.map { |example_id| double(id: example_id) }
      double(id: id, descendant_filtered_examples: examples)
    end

    let(:fingerprint) { { 'inclusions' => '{}', 'exclusions' => '{}' } }

    it 'reports a clean match when candidates are unchanged' do
      plan = plan_with([[candidate('g1', %w[e1 e2])]])
      drift = described_class.verify(
        plan: plan,
        live_groups: [live_group('g1', %w[e1 e2])],
        live_filter_fingerprint: fingerprint
      )
      expect(drift.any?).to be(false)
    end

    it 'detects a group that disappeared from the candidates' do
      plan = plan_with([[candidate('g1', %w[e1])], [candidate('g2', %w[e2])]])
      drift = described_class.verify(
        plan: plan,
        live_groups: [live_group('g2', %w[e2])],
        live_filter_fingerprint: fingerprint
      )
      expect(drift.missing_groups).to eq(['g1'])
      expect(drift.any?).to be(true)
    end

    it 'detects example-level changes while the group survives' do
      plan = plan_with([[candidate('g1', %w[e1 e2])]])
      drift = described_class.verify(
        plan: plan,
        live_groups: [live_group('g1', %w[e1 e3])],
        live_filter_fingerprint: fingerprint
      )
      change = drift.changed_groups.first
      expect(change.missing_example_ids).to eq(['e2'])
      expect(change.extra_example_ids).to eq(['e3'])
    end

    it 'flags a changed filter fingerprint' do
      plan = plan_with([[candidate('g1', %w[e1])]])
      drift = described_class.verify(
        plan: plan,
        live_groups: [live_group('g1', %w[e1])],
        live_filter_fingerprint: { 'inclusions' => '{tag: true}', 'exclusions' => '{}' }
      )
      expect(drift.filter_changed).to be(true)
    end
  end
end
