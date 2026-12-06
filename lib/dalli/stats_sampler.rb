# frozen_string_literal: true

module Dalli
  ##
  # Collects memcached stats over time and reports what can be compared safely.
  #
  # The ordinary Dalli::Client#stats call is a point-in-time read: each server
  # is asked in turn, and a server that cannot be reached contributes nil.  That
  # is useful for a dashboard, but it does not say whether a previous value and
  # a current value came from the same server process, from the same stats
  # generation, or even from the same sampling round.
  #
  # StatsSampler keeps a small per-server history.  A report contains the
  # current read (or nil when the server was unavailable), the previous
  # successful read, per-server timestamps, and only emits an interval when
  # continuity is proven.  An interval requires:
  #
  # * both reads completed successfully;
  # * the same server instance was observed in both reads;
  # * no cumulative counter moved backwards, which would show a restart or an
  #   administrator stats reset; and
  # * a positive amount of time elapsed between the two reads.
  #
  # A missing sampling round breaks the chain: a reset could have happened and
  # then climbed past the old value before the next successful read, so the
  # gap itself cannot prove continuity.  The recovery read becomes a new
  # baseline.  If identity cannot be established, or a counter reset is
  # visible, the report also keeps the previous counts for display but does
  # not offer them for health aggregation.
  class StatsSampler
    STAT_TYPES = %i[items slabs settings].freeze

    # These memcached stats are gauges or process metadata, not cumulative
    # counters.  A reduction in one of them is not evidence of a reset.
    NON_COUNTER_KEYS = %w[
      accepting_conns
      bytes
      connection_structures
      curr_connections
      curr_items
      hash_bytes
      hash_is_expanding
      hash_power_level
      libevent
      limit_maxbytes
      max_connections
      pid
      pointer_size
      reserved_fds
      rusage_system
      rusage_user
      slab_global_page_pool
      threads
      time
      uptime
      version
    ].freeze

    # memcached reports time and uptime in whole seconds, so a boot-time
    # estimate can differ by a second between reads without meaning a restart.
    BOOT_TIME_TOLERANCE_SECONDS = 2

    attr_reader :servers

    class << self
      def sample(servers, type = nil, **options)
        new(servers, **options).sample(type)
      end
      alias report sample
      alias collect sample
      alias snapshot sample
    end

    def initialize(servers = nil, clock: nil, monotonic_clock: nil, counter_keys: nil, **options)
      @servers = options.fetch(:servers, servers) || []
      @type = options[:type]
      @clock = clock || -> { Time.now }
      @monotonic_clock = monotonic_clock || default_monotonic_clock(clock)
      @counter_keys = counter_keys && Array(counter_keys).map(&:to_s)
      @states = {}
      @type_rounds = Hash.new(0)
      @round = 0
      @lock = Mutex.new
    end

    def servers=(servers)
      @lock.synchronize { @servers = servers || [] }
    end

    ##
    # Samples every configured server once and returns a report.  The return
    # value is a Hash so it can be serialized directly by dashboard code.
    def sample(type = nil, **options)
      type = options[:type] if options.key?(:type)
      type = @type if type.nil?
      type = normalize_type(type)
      @lock.synchronize { sample_locked(type) }
    end
    alias collect sample
    alias snapshot sample

    ##
    # Marks the named servers as having started a new stats generation.  The
    # next successful read is reported against the previous counts, but is not
    # treated as continuous.  This lets Client#reset_stats invalidate history
    # immediately instead of waiting for the counter drop to be inferred.
    def invalidate(names = nil)
      names = Array(names).map { |name| name.respond_to?(:name) ? name.name.to_s : name.to_s } unless names.nil?
      @lock.synchronize do
        if names
          @states.each do |(name, _type), state|
            invalidate_state(state) if names.include?(name)
          end
        else
          @states.each_value { |state| invalidate_state(state) }
        end
      end
      nil
    end

    private

    def default_monotonic_clock(clock)
      return -> { Process.clock_gettime(Process::CLOCK_MONOTONIC) } unless clock

      -> { clock.call.to_f }
    end

    def normalize_type(type)
      type = type.to_sym if type.respond_to?(:to_sym)
      STAT_TYPES.include?(type) ? type : nil
    end

    def sample_locked(type)
      @round += 1
      type_round = @type_rounds[type] += 1
      started_at = wall_now
      nodes = {}

      @servers.each do |server|
        name = server.name.to_s
        nodes[name] = sample_server(server, name, type, type_round)
      end

      finished_at = wall_now
      aggregate = build_aggregate(nodes, started_at, finished_at)
      current = nodes.transform_values { |node| node[:current] }
      previous = nodes.transform_values { |node| node[:previous] }

      report = {
        started_at: started_at,
        finished_at: finished_at,
        sampled_at: finished_at,
        type: type,
        round: @round,
        servers: nodes,
        nodes: nodes,
        samples: nodes,
        server_names: nodes.keys,
        aggregate: aggregate,
        health: aggregate,
        health_aggregate: aggregate,
        current: current,
        current_counts: current,
        previous: previous,
        previous_counts: previous,
        only_continuous_intervals: true
      }
      nodes.each { |name, node| report[name] = node }
      report
    end

    def sample_server(server, name, type, type_round)
      started_at = wall_now
      started_monotonic = monotonic_now
      state = @states[[name, type]] ||= new_state
      stats = nil
      error = nil
      reason = nil

      begin
        if server.alive?
          stats = server.request(:stats, type.to_s)
          reason = :empty_response if stats.nil?
        else
          reason = :not_alive
        end
      rescue StandardError => e
        error = e
        reason = :request_failed
      end

      completed_at = wall_now
      completed_monotonic = monotonic_now
      available = !stats.nil?
      sampled_at = available ? completed_at : nil
      sampled_monotonic = available ? completed_monotonic : nil
      missed_rounds = state[:missed_rounds]
      previous_sample = state[:last]
      previous_identity = previous_sample && previous_sample[:identity]

      unless available
        state[:missed_rounds] = missed_rounds + 1
        return build_node(
          name: name, available: false, status: :unavailable,
          stats: nil, sampled_at: nil, previous_sample: previous_sample,
          started_at: started_at, completed_at: completed_at,
          duration: completed_monotonic - started_monotonic, error: error, reason: reason,
          missed_rounds: missed_rounds + 1, identity: nil, identity_known: false,
          instance_replaced: nil, previous_generation: previous_sample && previous_sample[:generation],
          generation: generation_for(state), reset: false, comparable: false,
          interval: nil, spans_gap: false
        )
      end

      identity = identity_for(stats)
      identity_known = identity_known?(identity)
      current_generation, status, instance_replaced, reset =
        classify_sample(state, previous_sample, previous_identity, identity, stats)
      spans_gap = previous_sample && (missed_rounds.positive? || previous_sample[:type_round] < type_round - 1)

      comparison = compare_instances(previous_identity, identity) unless reset || instance_replaced
      comparable = !reset && !instance_replaced && !spans_gap && comparison == :same
      duration = previous_sample && sampled_monotonic - previous_sample[:sampled_monotonic]
      comparable &&= duration&.positive?
      status = :continuity_unknown if status == :continuous && spans_gap
      status = :not_comparable if status == :continuous && !comparable
      interval = if comparable
                   build_interval(previous_sample, stats, sampled_at, sampled_monotonic, duration)
                 end

      state[:generation] = current_generation
      state[:invalidated] = false
      state[:missed_rounds] = 0
      state[:last] = {
        stats: stats,
        sampled_at: sampled_at,
        sampled_monotonic: sampled_monotonic,
        identity: identity,
        generation: current_generation,
        round: @round,
        type_round: type_round
      }

      build_node(
        name: name, available: true, status: status,
        stats: stats, sampled_at: sampled_at, previous_sample: previous_sample,
        started_at: started_at, completed_at: completed_at,
        duration: completed_monotonic - started_monotonic, error: nil, reason: nil,
        missed_rounds: missed_rounds, identity: identity, identity_known: identity_known,
        instance_replaced: instance_replaced, previous_generation: previous_sample && previous_sample[:generation],
        generation: current_generation, reset: reset, comparable: comparable,
        interval: interval, spans_gap: spans_gap
      )
    end

    def classify_sample(state, previous_sample, previous_identity, identity, stats)
      if previous_sample.nil?
        generation = generation_for(state)
        state[:generation] = generation
        return [generation, :first_sample, nil, false]
      end

      previous_generation = previous_sample[:generation]

      if state[:invalidated]
        state[:generation] = [state[:generation], previous_generation + 1].max
        return [state[:generation], :reset, false, true]
      end

      comparison = compare_instances(previous_identity, identity)
      if comparison == :replaced
        generation = previous_generation + 1
        state[:generation] = generation
        return [generation, :instance_replaced, true, false]
      end

      if counter_reset?(previous_sample[:stats], stats)
        generation = previous_generation + 1
        state[:generation] = generation
        return [generation, :reset, false, true]
      end

      if comparison == :unknown
        state[:generation] = previous_generation
        return [previous_generation, :identity_unknown, nil, false]
      end

      state[:generation] = previous_generation
      [previous_generation, :continuous, false, false]
    end

    def generation_for(state)
      state[:generation].positive? ? state[:generation] : 1
    end

    def invalidate_state(state)
      state[:generation] = generation_for(state) + 1
      state[:invalidated] = true
    end

    def new_state
      { generation: 0, invalidated: false, missed_rounds: 0, last: nil }
    end

    def build_node(name:, available:, status:, stats:, sampled_at:, previous_sample:,
                   started_at:, completed_at:, duration:, error:, reason:, missed_rounds:, identity:,
                   identity_known:, instance_replaced:, previous_generation:, generation:, reset:, comparable:,
                   interval:, spans_gap:)
      previous = previous_sample && previous_sample[:stats]
      previous_sampled_at = previous_sample && previous_sample[:sampled_at]
      delta = interval && interval[:delta]
      rates = interval && interval[:rate]
      continuity = if comparable
                     :continuous
                   else
                     status
                   end
      error_details = error && { class: error.class.name, message: error.message }

      {
        name: name,
        server_name: name,
        available: available,
        status: status,
        round: @round,
        started_at: started_at,
        attempted_at: started_at,
        completed_at: completed_at,
        duration: duration,
        sampled_at: sampled_at,
        current_sampled_at: sampled_at,
        sample_time: sampled_at,
        sample: stats,
        current: stats,
        current_sample: stats,
        current_counts: stats,
        current_stats: stats,
        stats: stats,
        previous: previous,
        previous_sample: previous,
        previous_counts: previous,
        previous_stats: previous,
        previous_sampled_at: previous_sampled_at,
        previous_sample_time: previous_sampled_at,
        previous_generation: previous_generation,
        generation: generation,
        generation_id: generation,
        comparable: comparable,
        comparability: comparable,
        comparison: status,
        continuity: continuity,
        continuity_proven: comparable,
        identity: identity,
        instance: identity,
        instance_identity: identity,
        instance_id: identity && identity[:token],
        previous_identity: previous_sample && previous_sample[:identity],
        identity_known: identity_known,
        identity_unknown: status == :identity_unknown,
        instance_replaced: instance_replaced,
        replaced: instance_replaced,
        reset: reset,
        counter_reset: reset,
        generation_changed: !previous_generation.nil? && generation != previous_generation,
        new_generation: !previous_generation.nil? && generation != previous_generation,
        missing: !available,
        unavailable: !available,
        gap: spans_gap,
        continuity_unknown: %i[continuity_unknown identity_unknown].include?(status),
        interval: interval,
        delta: delta,
        deltas: delta,
        counter_deltas: delta,
        rate: rates,
        rates: rates,
        spans_gap: spans_gap,
        missed_rounds: missed_rounds,
        error: error_details,
        reason: reason
      }
    end

    def build_interval(previous_sample, stats, sampled_at, sampled_monotonic, duration)
      delta = counter_delta(previous_sample[:stats], stats)
      rates = delta.transform_values { |value| value.respond_to?(:to_f) ? value.to_f / duration : nil }

      {
        started_at: previous_sample[:sampled_at],
        finished_at: sampled_at,
        sampled_at: sampled_at,
        started_monotonic: previous_sample[:sampled_monotonic],
        finished_monotonic: sampled_monotonic,
        duration: duration,
        generation: previous_sample[:generation],
        delta: delta,
        counter_deltas: delta,
        rate: rates,
        rates: rates,
        spans_gap: false
      }
    end

    def build_aggregate(nodes, started_at, finished_at)
      contributors = []
      excluded = {}
      intervals = []
      counters = {}

      nodes.each do |name, node|
        interval = node[:interval]
        unless node[:comparable] && interval
          excluded[name] = node[:status]
          next
        end

        contributors << name
        intervals << interval
        interval[:delta].each do |counter, value|
          entry = (counters[counter] ||= { delta: 0, rate: 0.0, nodes: [] })
          entry[:delta] += value
          entry[:rate] += interval[:rate][counter].to_f
          entry[:nodes] << name
        end
      end

      deltas = counters.transform_values { |entry| entry[:delta] }
      rates = counters.transform_values { |entry| entry[:rate] }

      aggregate = {
        started_at: started_at,
        finished_at: finished_at,
        sampled_at: finished_at,
        counters: counters,
        delta: deltas,
        deltas: deltas,
        counter_deltas: deltas,
        rate: rates,
        rates: rates,
        counter_rates: rates,
        intervals: intervals,
        usable_intervals: intervals,
        proven_intervals: intervals,
        contributors: contributors,
        servers: contributors,
        server_names: contributors,
        excluded: excluded,
        excluded_servers: excluded.keys,
        complete: contributors.size == nodes.size,
        only_continuous_intervals: true
      }
      counters.each { |counter, entry| aggregate[counter] = entry }
      aggregate
    end

    def counter_reset?(previous_stats, current_stats)
      previous = counter_values(previous_stats)
      current = counter_values(current_stats)
      previous.any? do |key, value|
        current_value = current[key]
        !current_value.nil? && current_value < value
      end
    end

    def counter_delta(previous_stats, current_stats)
      previous = counter_values(previous_stats)
      current = counter_values(current_stats)
      previous.each_with_object({}) do |(key, value), delta|
        current_value = current[key]
        delta[key] = current_value - value unless current_value.nil?
      end
    end

    def counter_values(stats)
      return {} unless stats.respond_to?(:each_pair)

      stats.each_pair.each_with_object({}) do |(key, value), counters|
        key = key.to_s
        next unless counter_key?(key)

        numeric_value = numeric(value)
        counters[key] = numeric_value unless numeric_value.nil?
      end
    end

    def counter_key?(key)
      return @counter_keys.include?(key) unless @counter_keys.nil?

      !NON_COUNTER_KEYS.include?(key)
    end

    def numeric(value)
      return value if value.is_a?(Numeric)
      return nil if value.nil?

      string = value.to_s.strip
      return nil if string.empty?

      Integer(string, 10)
    rescue ArgumentError
      begin
        Float(string)
      rescue ArgumentError
        nil
      end
    end

    def identity_for(stats)
      pid = numeric(stat_value(stats, 'pid'))
      uptime = numeric(stat_value(stats, 'uptime'))
      server_time = numeric(stat_value(stats, 'time'))
      version = stat_value(stats, 'version')
      boot_at = server_time && uptime ? (server_time - uptime).to_i : nil
      known = !(pid.nil? && boot_at.nil?)
      token = if pid && boot_at
                "pid:#{pid};boot:#{boot_at}"
              elsif pid
                "pid:#{pid}"
              elsif boot_at
                "boot:#{boot_at}"
              end

      {
        pid: pid,
        uptime: uptime,
        server_time: server_time,
        boot_at: boot_at,
        version: version && version.to_s,
        token: token,
        known: known
      }
    end

    def identity_known?(identity)
      !!(identity && identity[:known])
    end

    def compare_instances(previous, current)
      return :unknown unless identity_known?(previous) && identity_known?(current)

      replaced = false
      compared = false

      if previous[:pid] && current[:pid]
        compared = true
        replaced = true if previous[:pid] != current[:pid]
      end

      if previous[:boot_at] && current[:boot_at]
        compared = true
        replaced = true if (previous[:boot_at] - current[:boot_at]).abs > BOOT_TIME_TOLERANCE_SECONDS
      end

      if previous[:uptime] && current[:uptime] && current[:uptime] < previous[:uptime]
        compared = true
        replaced = true
      end

      if previous[:version] && current[:version] && previous[:version] != current[:version]
        compared = true
        replaced = true
      end

      return :replaced if replaced
      return :same if compared

      :unknown
    end

    def stat_value(stats, key)
      return nil unless stats.respond_to?(:key?)
      return stats[key] if stats.key?(key)

      stats[key.to_sym]
    end

    def wall_now
      @clock.call
    end

    def monotonic_now
      @monotonic_clock.call
    end
  end
end
