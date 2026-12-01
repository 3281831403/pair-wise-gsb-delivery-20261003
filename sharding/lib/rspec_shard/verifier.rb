module RSpecShard
  # Compares an archived plan against the candidates the runner actually has
  # available in the current process, before any replay runs.
  #
  # The check is deliberately strict and never re-balances: if a group the plan
  # expects has disappeared (for example a tag now excludes it), it is reported
  # as a missing group and replay is refused. The group's work is not handed to
  # another shard behind the caller's back.
  class Verifier
    Drift = Struct.new(:missing_groups, :unexpected_groups, :changed_groups,
                       :filter_changed, keyword_init: true) do
      def any?
        missing_groups.any? || unexpected_groups.any? ||
          changed_groups.any? || filter_changed
      end
    end

    ChangedGroup = Struct.new(:id, :missing_example_ids, :extra_example_ids)

    def self.verify(plan:, live_groups:, live_filter_fingerprint:)
      new(plan, live_groups, live_filter_fingerprint).verify
    end

    def initialize(plan, live_groups, live_filter_fingerprint)
      @plan = plan
      @live_inventory = Collector.live_inventory(live_groups)
      @live_filter_fingerprint = live_filter_fingerprint
    end

    def verify
      planned = planned_inventory
      live = @live_inventory

      missing_groups = planned.keys.sort - live.keys
      unexpected_groups = live.keys.sort - planned.keys
      changed_groups = build_changed_groups(planned, live)
      filter_changed = @plan.filter_fingerprint != @live_filter_fingerprint

      Drift.new(
        missing_groups: missing_groups,
        unexpected_groups: unexpected_groups,
        changed_groups: changed_groups,
        filter_changed: filter_changed
      )
    end

    # Renders the drift report as human-readable lines.
    def self.render(drift, plan_fingerprint, live_fingerprint)
      lines = []

      if drift.filter_changed
        lines << 'Filter fingerprint changed since the plan was generated:'
        lines << "  planned: #{plan_fingerprint.inspect}"
        lines << "  current: #{live_fingerprint.inspect}"
      end

      drift.missing_groups.each do |id|
        lines << "missing group (no longer a runnable candidate): #{id}"
      end

      drift.unexpected_groups.each do |id|
        lines << "unexpected group (present now but absent from plan): #{id}"
      end

      drift.changed_groups.each do |change|
        change.missing_example_ids.each do |example_id|
          lines << "missing example in #{change.id}: #{example_id}"
        end
        change.extra_example_ids.each do |example_id|
          lines << "unexpected example in #{change.id}: #{example_id}"
        end
      end

      lines
    end

    private

    def planned_inventory
      @plan.shards.each_with_object({}) do |shard, inventory|
        shard.candidates.each do |candidate|
          inventory[candidate.id] = candidate.example_ids
        end
      end
    end

    def build_changed_groups(planned, live)
      (planned.keys & live.keys).sort.each_with_object([]) do |id, changes|
        missing_examples = planned[id] - live[id]
        extra_examples = live[id] - planned[id]
        next if missing_examples.empty? && extra_examples.empty?

        changes << ChangedGroup.new(id, missing_examples, extra_examples)
      end
    end
  end
end
