module RSpecShard
  # A single top-level example group treated as an indivisible unit of work.
  #
  # A top-level group keeps its whole context lifecycle together: the examples
  # inside share `before(:context)` / `after(:context)` hooks, so the planner is
  # intentionally not allowed to split two examples of one group across shards.
  class Candidate
    attr_reader :id, :description, :file_path, :line_number,
                :example_ids, :example_count, :weight, :estimated

    def initialize(id:, description:, file_path:, line_number:,
                   example_ids:, weight:, estimated:)
      @id = id
      @description = description
      @file_path = file_path
      @line_number = line_number
      @example_ids = example_ids
      @example_count = example_ids.size
      @weight = weight
      @estimated = estimated
    end

    def to_h
      {
        'id' => id,
        'description' => description,
        'file_path' => file_path,
        'line_number' => line_number,
        'example_ids' => example_ids,
        'example_count' => example_count,
        'estimated_seconds' => weight,
        'estimated' => estimated
      }
    end

    def self.from_h(hash)
      new(
        id: hash['id'],
        description: hash['description'],
        file_path: hash['file_path'],
        line_number: hash['line_number'],
        example_ids: hash['example_ids'],
        weight: hash['estimated_seconds'],
        estimated: hash['estimated']
      )
    end
  end

  # Balances whole top-level groups across a fixed number of shards.
  #
  # Groups are sorted by descending estimated weight (with the stable, public
  # group id used to break ties) and then placed one at a time into the shard
  # with the lightest current load. This is the classic
  # Longest-Processing-Time (LPT) greedy heuristic: it never splits a group, is
  # fully deterministic for a given candidate set, and is insensitive to the
  # order in which spec files happened to be loaded.
  class PlanBuilder
    def self.build(candidates, shard_count:, timing:)
      new(candidates, shard_count, timing).build
    end

    def initialize(candidates, shard_count, timing)
      raise ArgumentError, 'shard_count must be >= 1' if shard_count < 1

      @candidates = candidates
      @shard_count = shard_count
      @timing = timing
    end

    def build
      weighted = @candidates.map { |group| weigh(group) }
      ordered = weighted.sort_by { |candidate| [-candidate.weight, candidate.id] }

      shards = Array.new(@shard_count) { |index| Shard.new(index) }
      ordered.each do |candidate|
        target = shards.min_by { |shard| [shard.total_weight, shard.index] }
        target.add(candidate)
      end

      shards
    end

    private

    def weigh(group)
      example_ids = group.descendant_filtered_examples.map(&:id).sort
      measured = @timing.weight_for(example_ids)

      if measured.nil?
        weight = example_ids.size * Timing::DEFAULT_EXAMPLE_ESTIMATE
        estimated = true
      else
        weight = measured
        estimated = false
      end

      Candidate.new(
        id: group.id,
        description: group.top_level_description,
        file_path: group.metadata[:file_path],
        line_number: group.metadata[:line_number],
        example_ids: example_ids,
        weight: weight.round(6),
        estimated: estimated
      )
    end
  end

  # One bucket of the produced plan.
  class Shard
    attr_reader :index, :candidates

    def initialize(index)
      @index = index
      @candidates = []
    end

    def add(candidate)
      @candidates << candidate
    end

    def total_weight
      @candidates.inject(0.0) { |sum, candidate| sum + candidate.weight }
    end

    def group_ids
      @candidates.map(&:id)
    end

    def to_h
      {
        'index' => index,
        'total_estimated_seconds' => total_weight.round(6),
        'group_ids' => group_ids,
        'groups' => @candidates.map(&:to_h)
      }
    end
  end
end
