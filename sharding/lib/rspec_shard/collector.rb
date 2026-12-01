require 'rspec/core'

module RSpecShard
  # Loads spec files exactly the way a normal RSpec run would and returns the
  # top-level example groups that survive the runner's active filters.
  #
  # Only top-level groups are returned because they are the atomic sharding
  # unit: nested groups inherit the surrounding context lifecycle and must move
  # together with their parent.
  #
  # The same code path is used by the producer (plan generation) and the
  # consumer (replay verification), which guarantees the plan is built from and
  # checked against the runner's real file, line-number and tag filters rather
  # than a hand-maintained list.
  module Collector
    module_function

    # @param args [Array<String>] the exact command line args a normal
    #   `rspec` invocation would receive (files, `file:line`, ids and `-t` tags).
    # @return [Array<RSpec::Core::ExampleGroup>] runnable top-level groups.
    def top_level_groups(args, err: $stderr, out: $stdout)
      RSpec.reset

      options = RSpec::Core::ConfigurationOptions.new(args)
      configuration = RSpec.configuration
      configuration.error_stream = err
      configuration.output_stream = out

      options.configure(configuration)
      configuration.load_spec_files

      RSpec.world.example_groups.select do |group|
        group.descendant_filtered_examples.any?
      end
    end

    # A stable, human-readable fingerprint of the filters that produced the
    # candidate set. Recomputed at replay time so a changed tag/line filter is
    # detected rather than silently re-sharding the new candidates.
    def filter_fingerprint(configuration=RSpec.configuration)
      manager = configuration.filter_manager
      {
        'inclusions' => manager.inclusions.rules.inspect,
        'exclusions' => manager.exclusions.rules.inspect
      }
    end

    # Builds the live candidate inventory (group id -> example ids) for a set of
    # loaded groups, used by the replay drift check.
    def live_inventory(groups)
      groups.each_with_object({}) do |group, inventory|
        inventory[group.id] = group.descendant_filtered_examples.map(&:id).sort
      end
    end
  end
end
