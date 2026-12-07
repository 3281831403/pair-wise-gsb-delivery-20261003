# frozen_string_literal: true

module ActiveRecordDoctor # :nodoc:
  # Inspect whether the tables backing models exist on the connections those
  # models are actually bound to.
  #
  # Two models can point at the same table name while living on different
  # databases (for example a primary and an archive database). The table's
  # existence must therefore be established per binding instead of being
  # inferred from a single, shared connection. Every observation records the
  # connection role (and shard) it came from so that the source of a
  # conclusion can always be traced back and re-checked independently.
  #
  # An observation falls into one of three states:
  #
  # * +:present+ - the table was found on the binding's connection.
  # * +:missing+ - the catalog was queried successfully and the table is absent.
  # * +:insufficient+ - the catalog could not be queried (for example the
  #   connection raised while listing tables), so no conclusion about
  #   existence can be drawn yet.
  #
  # Observations are cached and keyed by the binding (role + shard) together
  # with the table name. A same-named table on another binding never inherits
  # another binding's state, and a later, narrower request only fills in the
  # bindings that have not been observed yet.
  module TableExistence
    # The table exists on the binding's connection.
    PRESENT = :present

    # The catalog was queried and confirmed the table is absent.
    MISSING = :missing

    # The catalog could not be queried, so existence is unknown.
    INSUFFICIENT = :insufficient

    # A concrete (role, shard) connection a model is bound to. +role+ and
    # +shard+ identify the binding for caching and reporting; +connection+ is
    # the object used to query the catalog.
    Binding = Struct.new(:role, :shard, :connection, keyword_init: true) do
      def key
        [role, shard]
      end

      def label
        shard.nil? ? role.to_s : "#{role}##{shard}"
      end
    end

    # The result of checking one table on one binding. +error+ is only set for
    # insufficient observations and keeps the underlying exception for
    # debugging.
    Observation = Struct.new(:model, :table, :binding, :state, :error, keyword_init: true) do
      def present?
        state == PRESENT
      end

      def missing?
        state == MISSING
      end

      def insufficient?
        state == INSUFFICIENT
      end

      def role
        binding.role
      end

      def shard
        binding.shard
      end

      def source
        binding.label
      end
    end

    # Stores observations for the duration of an inspection round.
    #
    # The cache is keyed by binding key and table name so that a table seen on
    # one connection can never satisfy a lookup for the same table name on
    # another connection. Looking up a binding that has never been observed
    # returns +nil+, allowing callers to request only the still-unobserved
    # parts on the next round.
    class Cache
      def initialize
        @observations = {}
      end

      def [](binding_key, table)
        table_cache = @observations[binding_key]
        return nil if table_cache.nil?

        table_cache[table.to_s]
      end

      def []=(binding_key, table, observation)
        @observations[binding_key] ||= {}
        @observations[binding_key][table.to_s] = observation
      end

      def observed?(binding_key, table)
        !self[binding_key, table].nil?
      end

      # Observed binding keys, i.e. the roles (and shards) this cache holds at
      # least one conclusion for.
      def observed_binding_keys
        @observations.keys
      end

      # Binding keys present in +binding_keys+ for which +table+ has not been
      # observed yet. Used to incrementally complete a partial inspection.
      def unobserved_for(binding_keys, table)
        binding_keys.reject { |binding_key| observed?(binding_key, table) }
      end

      def each_observation
        return enum_for(:each_observation) if !block_given?

        @observations.each_value do |table_cache|
          table_cache.each_value { |observation| yield(observation) }
        end
      end

      def observations
        each_observation.to_a
      end
    end

    # Resolves the concrete bindings (role/shard/connection triples) a model
    # is connected to. Applications and tests can supply their own resolver;
    # see +ActiveRecordBindingResolver+ for the Active Record implementation.
    #
    # A resolver must respond to +#bindings_for(model)+ and return an array of
    # +Binding+.
    class Inspector
      def initialize(resolver:, cache: Cache.new)
        @resolver = resolver
        @cache = cache
      end

      attr_reader :cache

      # Inspect every binding of each model and return a Report. Bindings that
      # were already observed in this cache are reused, so a repeated or
      # narrower run only queries the catalog for the still-unobserved parts.
      def inspect_models(models)
        observations =
          models.flat_map do |model|
            bindings = @resolver.bindings_for(model)
            bindings.map { |binding| observe(model, binding) }
          end

        Report.new(observations)
      end

      # Re-inspect only the bindings whose current observation is
      # insufficient, leaving present and missing conclusions untouched. This
      # is the entry point for "retry just what could not be observed".
      def retry_insufficient
        retried =
          insufficient_observations.map do |observation|
            reobserve(observation)
          end

        Report.new(retried)
      end

      def insufficient_observations
        cache.observations.select(&:insufficient?)
      end

      private

      def reobserve(observation)
        rebuilt = build_observation_for(
          model_name: observation.model,
          table: observation.table,
          binding: observation.binding
        )
        cache[observation.binding.key, observation.table] = rebuilt
        rebuilt
      end

      def observe(model, binding, force: false)
        table = model.table_name
        cached = force ? nil : cache[binding.key, table]
        return cached if !cached.nil?

        observation = build_observation_for(
          model_name: model.name,
          table: table,
          binding: binding
        )
        cache[binding.key, table] = observation
        observation
      end

      def build_observation_for(model_name:, table:, binding:)
        state =
          if binding.connection.data_source_exists?(table)
            PRESENT
          else
            MISSING
          end

        Observation.new(
          model: model_name,
          table: table,
          binding: binding,
          state: state
        )
      rescue => error # rubocop:disable Style/RescueStandardError
        Observation.new(
          model: model_name,
          table: table,
          binding: binding,
          state: INSUFFICIENT,
          error: error
        )
      end
    end

    # An immutable, comparable collection of observations for one inspection
    # round. It groups results by table and exposes the connection role behind
    # every conclusion so the sources can be compared side by side.
    class Report
      include Enumerable

      def initialize(observations)
        @observations = observations.dup.freeze
      end

      def each(&block)
        @observations.each(&block)
      end

      def observations
        @observations
      end

      def size
        @observations.size
      end

      def by_table
        @observations.group_by(&:table)
      end

      def for_table(table)
        @observations.select { |observation| observation.table == table.to_s }
      end

      def present
        @observations.select(&:present?)
      end

      def missing
        @observations.select(&:missing?)
      end

      def insufficient
        @observations.select(&:insufficient?)
      end

      # Tables confirmed absent on every binding they were observed on. A table
      # is only treated as truly missing when every observation of it is a
      # confirmed miss; any present or insufficient observation keeps it out of
      # this list so an unreadable catalog can never be misread as a missing
      # table.
      def confirmed_missing_tables
        by_table.select do |_table, table_observations|
          table_observations.all?(&:missing?)
        end.keys
      end

      # Aggregate state for one table across all of its bindings: present if
      # found anywhere, insufficient if no presence was confirmed but a binding
      # could not be read, and missing only when every binding confirmed the
      # absence.
      def state_for(table)
        table_observations = for_table(table)
        return nil if table_observations.empty?

        return PRESENT if table_observations.any?(&:present?)
        return INSUFFICIENT if table_observations.any?(&:insufficient?)

        MISSING
      end

      # Stable, human-readable lines suitable for diffing two reports or for
      # matching against expected output in tests.
      def to_lines
        @observations.map do |observation|
          "#{observation.table} #{observation.state} on #{observation.source} " \
            "(#{observation.model})"
        end.sort
      end

      def ==(other)
        other.is_a?(Report) && observations == other.observations
      end
      alias_method :eql?, :==

      def hash
        observations.hash
      end
    end
  end
end
