# frozen_string_literal: true

require "minitest/autorun"
require "minitest/mock"
require "active_record"
require "active_record_doctor"

class ActiveRecordDoctor::SequenceCapacityTest < Minitest::Test
  Column = Struct.new(:name, :type, :sql_type)
  FakeConnection = Struct.new(:adapter_name, :connection_id)

  def run(*args)
    ActiveRecordDoctor::Utils.stub(:sqlite?, false) do
      super(*args)
    end
  end

  CatalogDouble = Struct.new(:connection_id, :sequence_data, :table_max_id, :column_data) do
    attr_reader :column_calls, :sequence_calls, :max_calls

    def initialize(*args)
      super
      @column_calls = []
      @sequence_calls = []
      @max_calls = []
    end

    def source_name
      "local-catalog-double"
    end

    def column_sample(table:, column:)
      @column_calls << [table, column]
      column_data || {
        source: source_name,
        connection_id: connection_id,
        catalog_revision: 1,
        schema: "public",
        table: table,
        column: column
      }
    end

    def sequence_snapshot(table:, column:, column_sample: nil)
      @sequence_calls << [table, column, column_sample]
      if sequence_data[:deny]
        raise ActiveRecordDoctor::SequenceCapacity::Error,
              "permission denied for sequence catalog"
      end

      sequence_data.except(:deny).merge(
        source: source_name,
        connection_id: connection_id,
        table: table,
        column: column
      )
    end

    def table_maximum(table:, column:, sequence_sample: nil)
      @max_calls << [table, column]
      table_max_id
    end
  end

  RaceCatalog = Struct.new(:column_revision, :sequence_revision) do
    attr_reader :column_calls, :sequence_calls

    def initialize(column_revision: 1, sequence_revision: 2)
      super(column_revision, sequence_revision)
      @column_calls = []
      @sequence_calls = []
    end

    def source_name
      "local-race-catalog"
    end

    def column_sample(table:, column:)
      @column_calls << [table, column]
      {
        source: source_name,
        connection_id: "conn-race",
        catalog_revision: column_revision,
        schema: "public",
        table: table,
        column: column
      }
    end

    def sequence_snapshot(table:, column:, column_sample: nil)
      @sequence_calls << [table, column, column_sample]
      {
        source: source_name,
        connection_id: "conn-race",
        catalog_revision: sequence_revision,
        sequence_schema: "public",
        sequence_name: "jobs_renamed_id_seq",
        start_value: 1,
        increment_by: 1,
        minimum_value: 1,
        maximum_value: 100,
        cycle: false,
        called: true,
        reserved_through: 40,
        owned_schema: "public",
        owned_table: "jobs_renamed",
        owned_column: "id"
      }
    end

    def table_maximum(table:, column:, sequence_sample: nil)
      35
    end
  end

  def test_ascending_non_cyclic_sequence_reports_only_unreserved_positions
    catalog = CatalogDouble.new(
      "conn-west",
      {
        sequence_schema: "public",
        sequence_name: "jobs_id_seq",
        start_value: 90,
        increment_by: 2,
        minimum_value: 90,
        maximum_value: 100,
        cycle: false,
        called: true,
        reserved_through: 96,
        owned_table: "jobs",
        owned_column: "id",
        catalog_revision: 7
      },
      90
    )
    detector, output = run_detector(catalog)

    assert_equal(false, detector.run)
    assert_equal("change the type of jobs.id to bigint\n", output.string)

    receipt = detector.sequence_receipts.first
    assert_equal(:confirmed, receipt[:status])
    assert_equal("change the type of jobs.id to bigint", receipt[:diagnostic][:message])

    capacity = receipt[:capacity]
    assert_equal(:asc, capacity[:direction])
    assert_equal(2, capacity[:step])
    assert_equal(2, capacity[:remaining_count])
    assert_equal([98, 100], capacity[:unreserved_positions])
    assert_equal(98, capacity[:first_unreserved])
    assert_equal(100, capacity[:last_unreserved])
    assert_equal([90, 92, 94, 96], capacity[:reserved_positions])
    assert_equal([92, 94, 96], capacity[:possible_connection_reserved_positions])
    assert_equal(:unknown, capacity[:connection_headroom][:status])
    assert_includes(capacity[:connection_headroom][:reason], "per-connection")

    sources = receipt[:sources]
    assert_equal(
      ["column_catalog", "column_metadata", "sequence_catalog", "table_maximum"],
      sources.map { |source| source[:kind] }
    )
    sequence_source = sources.find { |source| source[:kind] == "sequence_catalog" }
    assert_equal("local-catalog-double", sequence_source[:source])
    assert_equal("conn-west", sequence_source[:connection_id])
    assert_equal(7, sequence_source[:revision])
    assert_equal([["jobs", "id"]], catalog.sequence_calls.map { |call| call.first(2) })
  end

  def test_descending_shard_same_table_name_uses_its_own_ownership
    catalog = CatalogDouble.new(
      "conn-east",
      {
        sequence_schema: "public",
        sequence_name: "jobs_id_seq",
        start_value: 20,
        increment_by: -2,
        minimum_value: 10,
        maximum_value: 20,
        cycle: false,
        called: true,
        reserved_through: 14,
        owned_table: "jobs",
        owned_column: "id",
        catalog_revision: 11
      },
      20
    )
    detector, output = run_detector(catalog)

    assert_equal(false, detector.run)
    assert_equal("change the type of jobs.id to bigint\n", output.string)

    receipt = detector.sequence_receipts.first
    assert_equal(:confirmed, receipt[:status])
    assert_equal("conn-east", receipt[:connection][:connection_id])
    assert_equal("jobs_id_seq", receipt[:sequence][:name])

    capacity = receipt[:capacity]
    assert_equal(:desc, capacity[:direction])
    assert_equal(2, capacity[:step])
    assert_equal(2, capacity[:remaining_count])
    assert_equal([12, 10], capacity[:unreserved_positions])
    assert_equal(10, capacity[:last_unreserved])
    assert_equal([20, 18, 16, 14], capacity[:reserved_positions])
    assert_equal([18, 16, 14], capacity[:possible_connection_reserved_positions])
    assert_equal(:unknown, capacity[:connection_headroom][:status])
  end

  def test_explicit_old_connection_lease_is_reported_as_evidence
    catalog = CatalogDouble.new(
      "conn-west",
      {
        sequence_schema: "public",
        sequence_name: "jobs_id_seq",
        start_value: 90,
        increment_by: 2,
        minimum_value: 90,
        maximum_value: 100,
        cycle: false,
        called: true,
        reserved_through: 96,
        owned_table: "jobs",
        owned_column: "id",
        connection_leases: [
          {
            connection_id: "old-west-connection",
            source: "local_connection_cache",
            available_positions: [92, 94, 96],
            reserved_positions: [92, 94, 96],
            observed_at: "2026-12-08T00:00:00Z"
          }
        ]
      },
      90
    )
    detector, _output = run_detector(catalog)
    detector.run

    receipt = detector.sequence_receipts.first
    headroom = receipt[:capacity][:connection_headroom]
    assert_equal(:observed, headroom[:status])
    assert_equal(3, headroom[:available_position_count])
    assert_equal([92, 94, 96], headroom[:leases].first[:available_positions])
    assert_equal("old-west-connection", headroom[:leases].first[:connection_id])
  end

  def test_never_called_start_is_included_as_current_remaining_position
    catalog = CatalogDouble.new(
      "conn-uncalled",
      {
        sequence_schema: "public",
        sequence_name: "jobs_id_seq",
        start_value: 1,
        increment_by: 2,
        minimum_value: 1,
        maximum_value: 9,
        cycle: false,
        called: false,
        last_value: 1,
        owned_table: "jobs",
        owned_column: "id"
      },
      nil
    )
    detector, output = run_detector(catalog)

    assert_equal(false, detector.run)
    assert_equal("change the type of jobs.id to bigint\n", output.string)

    capacity = detector.sequence_receipts.first[:capacity]
    assert_equal("never_called_start_is_first_allocation", capacity[:cursor_basis])
    assert_nil(capacity[:cursor])
    assert_equal(5, capacity[:remaining_count])
    assert_equal([1, 3, 5, 7, 9], capacity[:unreserved_positions])
  end

  def test_cyclic_sequence_does_not_count_wrapped_repeated_numbers
    catalog = CatalogDouble.new(
      "conn-cycle",
      {
        sequence_schema: "public",
        sequence_name: "jobs_id_seq",
        start_value: 1,
        increment_by: 1,
        minimum_value: 1,
        maximum_value: 10,
        cycle: true,
        called: true,
        reserved_through: 10,
        owned_table: "jobs",
        owned_column: "id"
      },
      10
    )
    detector, _output = run_detector(catalog)
    detector.run

    receipt = detector.sequence_receipts.first
    capacity = receipt[:capacity]
    assert_equal(0, capacity[:remaining_count])
    assert_equal([], capacity[:unreserved_positions])
    assert_equal(1, capacity[:wrap_target_position])
    refute(capacity[:wrapped_positions_counted_as_headroom])
    assert(capacity[:uncertainties].any? { |message| message.start_with?("cycle_wrap_reuses_identifiers:") })
  end

  def test_ownership_change_between_column_and_sequence_samples_is_not_counted
    catalog = RaceCatalog.new
    detector, output = run_detector(catalog)

    assert_equal(false, detector.run)
    assert_equal("change the type of jobs.id to bigint\n", output.string)

    receipt = detector.sequence_receipts.first
    assert_equal(:ownership_changed, receipt[:status])
    assert_nil(receipt[:capacity][:remaining_count])
    assert_equal([], receipt[:capacity][:unreserved_positions])
    assert(receipt[:uncertainties].any? { |message| message.include?("ownership_changed_between_samples") })

    source_kinds = receipt[:sources].map { |source| source[:kind] }
    assert_includes(source_kinds, "column_catalog")
    assert_includes(source_kinds, "sequence_catalog")
    assert_equal(1, receipt[:sources].find { |source| source[:kind] == "column_catalog" }[:revision])
    assert_equal(2, receipt[:sources].find { |source| source[:kind] == "sequence_catalog" }[:revision])
    assert_equal("change the type of jobs.id to bigint", receipt[:diagnostic][:message])
    assert_equal([["jobs", "id"]], catalog.column_calls)
    assert_equal([["jobs", "id"]], catalog.sequence_calls.map { |call| call.first(2) })
  end

  def test_missing_sequence_permission_keeps_type_diagnostic_and_reason
    catalog = CatalogDouble.new(
      "conn-denied",
      { deny: true, sequence_name: "jobs_id_seq" },
      nil
    )
    detector, output = run_detector(catalog)

    assert_equal(false, detector.run)
    assert_equal("change the type of jobs.id to bigint\n", output.string)

    receipt = detector.sequence_receipts.first
    assert_equal(:unavailable, receipt[:status])
    assert_nil(receipt[:capacity][:remaining_count])
    assert(receipt[:uncertainties].first.include?("permission denied for sequence catalog"))
    assert_equal("change the type of jobs.id to bigint", receipt[:diagnostic][:message])
    assert_equal(
      ["column_catalog", "column_metadata"],
      receipt[:sources].map { |source| source[:kind] }
    )
    assert_equal("local-catalog-double", receipt[:sources].first[:source])
  end

  def test_sequence_entry_accepts_catalog_without_detector_scan
    catalog = CatalogDouble.new(
      "conn-direct",
      {
        sequence_schema: "public",
        sequence_name: "jobs_id_seq",
        start_value: 1,
        increment_by: 2,
        minimum_value: 1,
        maximum_value: 5,
        cycle: false,
        called: false,
        owned_table: "jobs",
        owned_column: "id"
      },
      nil
    )
    detector, _output = run_detector(catalog)
    column = Column.new("id", :integer, "integer")

    receipt = detector.sequence_headroom("jobs", column, catalog: catalog)
    assert_equal(:confirmed, receipt[:status])
    assert_equal(3, receipt[:capacity][:remaining_count])
    assert_equal([1, 3, 5], receipt[:capacity][:unreserved_positions])
  end

  private

  def run_detector(catalog)
    output = StringIO.new
    detector = ActiveRecordDoctor::Detectors::ShortPrimaryKeyType.new(
      config: {},
      logger: ActiveRecordDoctor::Logger::Dummy.new,
      io: output
    )
    column = Column.new("id", :integer, "integer")

    detector.define_singleton_method(:config) do |key|
      key == :enabled ? true : []
    end
    detector.define_singleton_method(:log) { |*_arguments, &block| block&.call }
    detector.define_singleton_method(:each_table) do |except:, &block|
      block.call("jobs")
    end
    detector.define_singleton_method(:primary_key) { |_table| column }
    connection_id = catalog.respond_to?(:connection_id) ? catalog.connection_id : "conn-race"
    detector.define_singleton_method(:connection) { FakeConnection.new("PostgreSQL", connection_id) }
    detector.sequence_catalog = catalog

    [detector, output]
  end
end
