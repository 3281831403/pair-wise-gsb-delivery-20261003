# frozen_string_literal: true

# This integration test drives the real Active Record multi-database machinery
# with in-memory SQLite databases, so it needs neither MySQL/PostgreSQL nor the
# full test/setup.rb harness. It covers the primary/archive/shard topology from
# the feature description.

require "active_record"
require "sqlite3"
require "stringio"
require "minitest/autorun"

require "active_record_doctor"

module ActiveRecordDoctor
  module TableExistence
    module Integration
      ActiveRecord::Base.configurations =
        {
          "default_env" => {
            "primary" => { "adapter" => "sqlite3", "database" => ":memory:" },
            "archive" => { "adapter" => "sqlite3", "database" => ":memory:" },
            "shard_one" => { "adapter" => "sqlite3", "database" => ":memory:" },
            "shard_two" => { "adapter" => "sqlite3", "database" => ":memory:" }
          }
        }

      ActiveRecord::Base.establish_connection(
        adapter: "sqlite3",
        database: ":memory:"
      )

      class PrimaryBase < ActiveRecord::Base
        self.abstract_class = true
        connects_to database: { writing: :primary }
      end

      class ArchiveBase < ActiveRecord::Base
        self.abstract_class = true
        connects_to database: { writing: :archive }
      end

      class ShardBase < ActiveRecord::Base
        self.abstract_class = true
        connects_to shards: {
          default: { writing: :shard_one },
          shard_two: { writing: :shard_two }
        }
      end

      class PrimaryFeed < PrimaryBase
        self.table_name = "feeds"
      end

      class ArchiveFeed < ArchiveBase
        self.table_name = "feeds"
      end

      class ShardFeed < ShardBase
        self.table_name = "feeds"
      end

      # A model on the default, single-database connection (no connects_to).
      class LegacyFeed < ActiveRecord::Base
        self.table_name = "legacy_feeds"
      end
    end
  end
end

class ActiveRecordDoctor::TableExistence::ActiveRecordIntegrationTest < Minitest::Test
  include ActiveRecordDoctor::TableExistence::Integration

  def setup
    # The primary database and the second shard carry the feeds table. The
    # archive database intentionally lacks it, and the first shard's catalog is
    # made unreadable to simulate an observation gap.
    primary_connection.create_table(:feeds) if !primary_connection.data_source_exists?(:feeds)
    shard_two_connection.create_table(:feeds) if !shard_two_connection.data_source_exists?(:feeds)
    make_catalog_unreadable(shard_one_connection)
  end

  def test_reports_present_missing_and_insufficient_with_real_roles
    report = inspector.inspect_models([PrimaryFeed, ArchiveFeed, ShardFeed])

    primary = observation_for(report, PrimaryFeed, :primary)
    archive = observation_for(report, ArchiveFeed, :archive)
    shard_default = observation_for(report, ShardFeed, :shard_one)
    shard_two = observation_for(report, ShardFeed, :shard_two)

    assert_equal(ActiveRecordDoctor::TableExistence::PRESENT, primary.state)
    assert_equal("primary", primary.source)

    assert_equal(ActiveRecordDoctor::TableExistence::MISSING, archive.state)
    assert_equal("archive", archive.source)

    assert_equal(ActiveRecordDoctor::TableExistence::INSUFFICIENT, shard_default.state)
    assert_kind_of(RuntimeError, shard_default.error)

    assert_equal(ActiveRecordDoctor::TableExistence::PRESENT, shard_two.state)
    assert_equal("shard_two#shard_two", shard_two.source)
  end

  def test_a_sharded_model_exposes_every_coverage_point
    report = inspector.inspect_models([ShardFeed])
    observations = report.for_table("feeds")

    assert_equal([nil, :shard_two], observations.map(&:shard).sort_by(&:to_s))
    assert_equal(
      [[:shard_one, nil], [:shard_two, :shard_two]].sort,
      observations.map { |observation| observation.binding.key }.sort
    )
  end

  def test_a_second_round_only_queries_binding_keys_not_observed_yet
    queries = count_catalog_queries(primary_connection)

    inspector.inspect_models([PrimaryFeed])
    inspector.inspect_models([PrimaryFeed, ArchiveFeed])

    assert_equal(1, queries.call, "the primary catalog must be queried only once")
  end

  def test_detector_keeps_legacy_report_and_treats_unreadable_catalog_as_inconclusive
    io = StringIO.new
    runner = ActiveRecordDoctor::Runner.new(
      config: ActiveRecordDoctor.load_config_with_defaults(nil),
      logger: ActiveRecordDoctor::Logger::Dummy.new,
      io: io
    )

    success = runner.run_one(:undefined_table_references)

    refute(success)
    assert_equal(
      "ActiveRecordDoctor::TableExistence::Integration::ArchiveFeed references a non-existent " \
        "table or view named feeds\n" \
        "ActiveRecordDoctor::TableExistence::Integration::LegacyFeed references a non-existent " \
        "table or view named legacy_feeds\n",
      io.string
    )
  end

  def test_confirmed_missing_excludes_tables_with_a_present_or_unread_binding
    report = inspector.inspect_models([PrimaryFeed, ArchiveFeed, ShardFeed])

    refute_includes(report.confirmed_missing_tables, "feeds")
    assert_equal(ActiveRecordDoctor::TableExistence::PRESENT, report.state_for("feeds"))

    archive_only = ActiveRecordDoctor::TableExistence::Inspector.new(
      resolver: ActiveRecordDoctor::TableExistence::ActiveRecordBindingResolver.new
    ).inspect_models([ArchiveFeed])

    assert_includes(archive_only.confirmed_missing_tables, "feeds")
    assert_equal(ActiveRecordDoctor::TableExistence::MISSING, archive_only.state_for("feeds"))
  end

  def test_legacy_single_database_model_is_resolved_to_its_own_connection
    report = ActiveRecordDoctor::TableExistence::Inspector.new(
      resolver: ActiveRecordDoctor::TableExistence::ActiveRecordBindingResolver.new
    ).inspect_models([LegacyFeed])

    observation = report.observations.first
    assert_equal(ActiveRecordDoctor::TableExistence::MISSING, observation.state)
    assert_nil(observation.shard)
    assert_equal("legacy_feeds", observation.table)
  end

  private

  def inspector
    @inspector ||= ActiveRecordDoctor::TableExistence::Inspector.new(
      resolver: ActiveRecordDoctor::TableExistence::ActiveRecordBindingResolver.new
    )
  end

  def observation_for(report, model, role)
    report.observations.find do |observation|
      observation.model == model.name && observation.role == role
    end
  end

  def pool_config_for(owner_name, role, shard)
    pool_manager =
      PrimaryBase.connection_handler.send(:get_pool_manager, owner_name)
    pool_manager.get_pool_config(role, shard)
  end

  def primary_connection
    pool_config_for("ActiveRecordDoctor::TableExistence::Integration::PrimaryBase", :writing, :default)
      .pool.lease_connection
  end

  def shard_one_connection
    pool_config_for("ActiveRecordDoctor::TableExistence::Integration::ShardBase", :writing, :default)
      .pool.lease_connection
  end

  def shard_two_connection
    pool_config_for("ActiveRecordDoctor::TableExistence::Integration::ShardBase", :writing, :shard_two)
      .pool.lease_connection
  end

  def make_catalog_unreadable(connection)
    connection.define_singleton_method(:data_source_exists?) do |_table|
      raise RuntimeError, "catalog unavailable"
    end
  end

  def count_catalog_queries(connection)
    counter = [0]
    original = connection.method(:data_source_exists?)
    connection.define_singleton_method(:data_source_exists?) do |table|
      counter[0] += 1
      original.call(table)
    end
    -> { counter[0] }
  end
end
