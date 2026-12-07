# frozen_string_literal: true

require "minitest/autorun"
require "active_record_doctor/table_existence"

module ActiveRecordDoctor::TableExistence
  # A stand-in for an Active Record connection. +tables+ decides what the
  # catalog reports; when +raises+ is set the catalog query blows up to mimic
  # a connection whose directory cannot be read.
  class FakeConnection
    def initialize(tables: [], raises: nil)
      @tables = tables
      @raises = raises
    end

    attr_reader :queries

    def data_source_exists?(table)
      @queries ||= []
      @queries << table
      raise(@raises) if @raises

      @tables.include?(table.to_s)
    end
  end

  # A stand-in for an Active Record model, exposing only the surface the
  # inspector relies on.
  FakeModel = Struct.new(:name, :table_name, keyword_init: true)

  # Resolver driven by an explicit model -> bindings map, allowing the tests
  # to express primary/archive/shard topologies without real databases.
  class FakeResolver
    def initialize(mapping)
      @mapping = mapping
    end

    def bindings_for(model)
      @mapping.fetch(model)
    end
  end

  class TableExistenceTest < Minitest::Test
    def test_present_missing_and_insufficient_are_distinguished_per_binding
      primary = FakeConnection.new(tables: ["feeds"])
      archive = FakeConnection.new(tables: [])
      shard = FakeConnection.new(raises: RuntimeError.new("catalog unavailable"))

      primary_model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      archive_model = FakeModel.new(name: "ArchiveFeed", table_name: "feeds")
      shard_model = FakeModel.new(name: "ShardFeed", table_name: "feeds")

      resolver = FakeResolver.new(
        primary_model => [Binding.new(role: :primary, shard: nil, connection: primary)],
        archive_model => [Binding.new(role: :archive, shard: nil, connection: archive)],
        shard_model => [
          Binding.new(role: :shard_one, shard: :shard_one, connection: shard)
        ]
      )

      report = Inspector.new(resolver: resolver).inspect_models(
        [primary_model, archive_model, shard_model]
      )

      assert_equal(
        PRESENT,
        report.for_table("feeds").find { |o| o.role == :primary }.state
      )
      assert_equal(
        MISSING,
        report.for_table("feeds").find { |o| o.role == :archive }.state
      )
      assert_equal(
        INSUFFICIENT,
        report.for_table("feeds").find { |o| o.role == :shard_one }.state
      )
    end

    def test_each_observation_carries_its_connection_role_and_source
      connection = FakeConnection.new(tables: ["feeds"])
      model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      binding = Binding.new(role: :primary, shard: nil, connection: connection)
      resolver = FakeResolver.new(model => [binding])

      observation = Inspector.new(resolver: resolver).inspect_models([model]).first

      assert_equal(:primary, observation.role)
      assert_nil(observation.shard)
      assert_equal("primary", observation.source)
      assert_equal("PrimaryFeed", observation.model)
      assert_equal("feeds", observation.table)
    end

    def test_sharded_binding_label_includes_the_shard
      binding = Binding.new(role: :primary, shard: :shard_two, connection: FakeConnection.new)
      assert_equal("primary#shard_two", binding.label)
    end

    def test_same_named_table_never_inherits_another_binding_state
      primary = FakeConnection.new(tables: ["feeds"])
      archive = FakeConnection.new(tables: [])

      primary_model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      archive_model = FakeModel.new(name: "ArchiveFeed", table_name: "feeds")
      resolver = FakeResolver.new(
        primary_model => [Binding.new(role: :primary, shard: nil, connection: primary)],
        archive_model => [Binding.new(role: :archive, shard: nil, connection: archive)]
      )

      report = Inspector.new(resolver: resolver).inspect_models(
        [primary_model, archive_model]
      )

      states = report.for_table("feeds").map(&:state).sort
      assert_equal([MISSING, PRESENT], states)
      assert_equal(1, primary.queries.count("feeds"))
      assert_equal(1, archive.queries.count("feeds"))
      refute_includes(report.confirmed_missing_tables, "feeds")
    end

    def test_a_model_bound_to_multiple_shards_reports_every_coverage_point
      shard_one = FakeConnection.new(tables: ["feeds"])
      shard_two = FakeConnection.new(tables: [])
      model = FakeModel.new(name: "ShardFeed", table_name: "feeds")
      resolver = FakeResolver.new(
        model => [
          Binding.new(role: :shard_db, shard: :default, connection: shard_one),
          Binding.new(role: :shard_db, shard: :shard_two, connection: shard_two)
        ]
      )

      report = Inspector.new(resolver: resolver).inspect_models([model])

      observations = report.for_table("feeds")
      assert_equal([:default, :shard_two], observations.map(&:shard))
      assert_equal([MISSING, PRESENT], observations.map(&:state).sort)
      assert_equal(
        [[:shard_db, :default], [:shard_db, :shard_two]],
        observations.map { |o| o.binding.key }
      )
    end

    def test_confirmed_missing_requires_every_binding_to_confirm_absence
      model_a = FakeModel.new(name: "ArchiveFeed", table_name: "feeds")
      model_b = FakeModel.new(name: "OtherFeed", table_name: "other")
      resolver = FakeResolver.new(
        model_a => [Binding.new(role: :archive, shard: nil, connection: FakeConnection.new)],
        model_b => [Binding.new(role: :archive, shard: nil, connection: FakeConnection.new)]
      )

      report = Inspector.new(resolver: resolver).inspect_models([model_a, model_b])

      assert_equal(["feeds", "other"].sort, report.confirmed_missing_tables.sort)
      assert_equal(MISSING, report.state_for("feeds"))
    end

    def test_insufficient_observation_is_not_reported_as_missing
      model = FakeModel.new(name: "ShardFeed", table_name: "feeds")
      connection = FakeConnection.new(raises: RuntimeError.new("boom"))
      resolver = FakeResolver.new(
        model => [Binding.new(role: :shard_one, shard: nil, connection: connection)]
      )

      report = Inspector.new(resolver: resolver).inspect_models([model])

      assert_equal(INSUFFICIENT, report.state_for("feeds"))
      assert_empty(report.confirmed_missing_tables)
      assert_kind_of(RuntimeError, report.insufficient.first.error)
    end

    def test_cache_is_scoped_per_binding_and_table
      cache = Cache.new
      primary_binding = Binding.new(role: :primary, shard: nil, connection: FakeConnection.new)
      archive_binding = Binding.new(role: :archive, shard: nil, connection: FakeConnection.new)

      cache[primary_binding.key, "feeds"] = Observation.new(
        model: "PrimaryFeed", table: "feeds", binding: primary_binding, state: PRESENT
      )

      assert(cache.observed?(primary_binding.key, "feeds"))
      refute(cache.observed?(archive_binding.key, "feeds"))
      assert_nil(cache[archive_binding.key, "feeds"])
      assert_equal(
        [archive_binding.key],
        cache.unobserved_for([primary_binding.key, archive_binding.key], "feeds")
      )
    end

    def test_repeated_run_only_queries_unobserved_bindings
      primary = FakeConnection.new(tables: ["feeds"])
      archive = FakeConnection.new(tables: [])
      primary_model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      archive_model = FakeModel.new(name: "ArchiveFeed", table_name: "feeds")
      resolver = FakeResolver.new(
        primary_model => [Binding.new(role: :primary, shard: nil, connection: primary)],
        archive_model => [Binding.new(role: :archive, shard: nil, connection: archive)]
      )

      inspector = Inspector.new(resolver: resolver)
      inspector.inspect_models([primary_model])
      inspector.inspect_models([primary_model, archive_model])

      assert_equal(1, primary.queries.count("feeds"))
      assert_equal(1, archive.queries.count("feeds"))
      assert_equal(
        [[:primary, nil], [:archive, nil]].sort,
        inspector.cache.observed_binding_keys.sort
      )
    end

    def test_retry_insufficient_only_rechecks_inconclusive_bindings
      good = FakeConnection.new(tables: ["feeds"])
      flaky = FakeConnection.new(tables: ["feeds"], raises: RuntimeError.new("temporary"))
      model_good = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      model_flaky = FakeModel.new(name: "ShardFeed", table_name: "feeds")
      resolver = FakeResolver.new(
        model_good => [Binding.new(role: :primary, shard: nil, connection: good)],
        model_flaky => [Binding.new(role: :shard_one, shard: nil, connection: flaky)]
      )

      inspector = Inspector.new(resolver: resolver)
      inspector.inspect_models([model_good, model_flaky])
      assert_equal(1, inspector.insufficient_observations.size)

      flaky.instance_variable_set(:@raises, nil)
      retried = inspector.retry_insufficient

      assert_equal(PRESENT, retried.first.state)
      assert_empty(inspector.insufficient_observations)
      assert_equal(1, good.queries.count("feeds"))
    end

    def test_a_narrow_request_does_not_alter_earlier_observations
      primary = FakeConnection.new(tables: ["feeds"])
      archive = FakeConnection.new(tables: [])
      primary_model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      archive_model = FakeModel.new(name: "ArchiveFeed", table_name: "feeds")
      resolver = FakeResolver.new(
        primary_model => [Binding.new(role: :primary, shard: nil, connection: primary)],
        archive_model => [Binding.new(role: :archive, shard: nil, connection: archive)]
      )

      inspector = Inspector.new(resolver: resolver)
      first = inspector.inspect_models([primary_model, archive_model])
      narrow = inspector.inspect_models([primary_model])

      assert_equal(2, first.size)
      assert_equal(1, narrow.size)
      assert_equal(PRESENT, narrow.first.state)
      assert_equal(1, primary.queries.count("feeds"))
      assert_equal(1, archive.queries.count("feeds"))
    end

    def test_each_inspector_keeps_its_own_round_scoped_cache
      primary = FakeConnection.new(tables: ["feeds"])
      archive = FakeConnection.new(tables: [])
      primary_model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      archive_model = FakeModel.new(name: "ArchiveFeed", table_name: "feeds")

      build =
        lambda do
          mapping = {
            primary_model => [Binding.new(role: :primary, shard: nil, connection: primary)],
            archive_model => [Binding.new(role: :archive, shard: nil, connection: archive)]
          }
          Inspector.new(resolver: FakeResolver.new(mapping))
        end

      build.call.inspect_models([primary_model, archive_model])
      narrow_inspector = build.call
      narrow = narrow_inspector.inspect_models([primary_model])

      # A fresh inspection round starts from an empty cache, so a single-database
      # request neither reuses nor mutates the conclusions of the earlier round.
      assert_equal(1, narrow.size)
      assert_equal([[:primary, nil]], narrow_inspector.cache.observed_binding_keys)
    end

    def test_role_change_refreshes_through_a_distinct_binding_key
      old_role = Binding.new(role: :primary, shard: nil, connection: FakeConnection.new)
      # A re-pointed connection surfaces under a new role label; the cache must
      # treat it as a fresh source rather than inherit the previous conclusion.
      new_role = Binding.new(role: :replica, shard: nil, connection: FakeConnection.new)
      cache = Cache.new
      cache[old_role.key, "feeds"] = Observation.new(
        model: "Feed", table: "feeds", binding: old_role, state: MISSING
      )

      refute(cache.observed?(new_role.key, "feeds"))
      assert_equal(
        [new_role.key],
        cache.unobserved_for([old_role.key, new_role.key], "feeds")
      )
    end

    def test_report_lines_are_stable_and_comparable
      model = FakeModel.new(name: "PrimaryFeed", table_name: "feeds")
      resolver = FakeResolver.new(
        model => [
          Binding.new(role: :primary, shard: nil, connection: FakeConnection.new(tables: ["feeds"]))
        ]
      )

      report = Inspector.new(resolver: resolver).inspect_models([model])

      assert_equal(
        ["feeds present on primary (PrimaryFeed)"],
        report.to_lines
      )
    end
  end
end
