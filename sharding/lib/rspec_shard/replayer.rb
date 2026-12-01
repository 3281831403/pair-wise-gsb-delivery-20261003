module RSpecShard
  # Selects one shard from an archived plan and runs it in the current process.
  #
  # The replay never re-plans. It first rebuilds the live candidate set using
  # the runner's current filters, compares it to the plan, and aborts with a
  # concrete drift report when they differ. Only when the candidates match does
  # it restrict the already-filtered world to the shard's groups and run them.
  class Replayer
    def self.run(plan_path:, shard_index:, filter_args:, out: $stdout, err: $stderr,
                 strict: true)
      new(plan_path, filter_args, out, err, strict).run(shard_index)
    end

    def initialize(plan_path, filter_args, out, err, strict)
      @plan = Plan.read(plan_path)
      @filter_args = filter_args
      @out = out
      @err = err
      @strict = strict
    end

    def run(shard_index)
      shard = @plan.shard(shard_index)

      live_groups = Collector.top_level_groups(@filter_args, err: @err, out: @out)
      configuration = RSpec.configuration
      live_fingerprint = Collector.filter_fingerprint(configuration)

      drift = Verifier.verify(
        plan: @plan,
        live_groups: live_groups,
        live_filter_fingerprint: live_fingerprint
      )

      if drift.any?
        report_drift(drift, live_fingerprint)
        return failure_exit_code if @strict
      end

      restrict_world_to(shard)
      run_loaded_suite
    end

    private

    def report_drift(drift, live_fingerprint)
      @err.puts 'RSpec shard replay refused: plan does not match current candidates.'
      Verifier.render(drift, @plan.filter_fingerprint, live_fingerprint).each do |line|
        @err.puts "  #{line}"
      end
      @err.puts 'No shard was executed; the missing group was not reassigned to another shard.'
    end

    # Keep only this shard's groups in the already-loaded, already-filtered
    # world. The user's file/line/tag filters were applied during collection,
    # so restricting the group list here cannot re-introduce filtered-out
    # examples. (Passing an id as a positional run target would instead take
    # precedence over those tag filters in RSpec's filter manager, which is why
    # the group list -- not the CLI id rule -- is used to select the shard.)
    def restrict_world_to(shard)
      wanted = shard.group_ids
      RSpec.world.example_groups.select! { |group| wanted.include?(group.id) }
    end

    # Drives the configured runner against the groups currently in the world,
    # bypassing `Runner.run` so files are not re-parsed/reloaded. Hooks and
    # formatters registered during collection remain active.
    def run_loaded_suite
      runner = RSpec::Core::Runner.new(
        RSpec::Core::ConfigurationOptions.new([]),
        RSpec.configuration,
        RSpec.world
      )
      runner.run_specs(RSpec.world.ordered_example_groups)
    end

    def failure_exit_code
      RSpec.configuration.failure_exit_code
    rescue StandardError
      1
    end
  end
end
