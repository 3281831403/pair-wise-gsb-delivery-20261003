# frozen_string_literal: true

require "minitest/autorun"
require "active_record"
require "active_record_doctor"
require "stringio"

class MismatchedForeignKeyTypeCompositeEvidenceTest < Minitest::Test
  Detector = ActiveRecordDoctor::Detectors::MismatchedForeignKeyType
  Scanner = Detector::PairScanner

  Column = Struct.new(:name, :sql_type, keyword_init: true)
  Constraint = Struct.new(:name, :column, :to_table, :primary_key, keyword_init: true)
  CatalogConnection = Struct.new(:adapter_name, :tables, :domain_definitions, keyword_init: true) do
    def columns(table_name)
      tables.fetch(table_name, [])
    end

    def domain_definition(name, _column = nil)
      domain_definitions&.fetch(name, nil)
    end
  end

  def test_pairs_follow_constraint_order_and_fold_integer_alias
    constraint = Constraint.new(
      name: "order_trap_fk",
      column: [:tenant_z, :user_a],
      to_table: "users",
      primary_key: [:tenant_id, :id]
    )
    connection = CatalogConnection.new(
      adapter_name: "SQLite",
      tables: {
        "members" => [
          Column.new(name: "tenant_z", sql_type: "int4"),
          Column.new(name: "user_a", sql_type: "smallint")
        ],
        "users" => [
          Column.new(name: "tenant_id", sql_type: "integer"),
          Column.new(name: "id", sql_type: "bigint")
        ]
      }
    )

    readings = Scanner.new.inspect(
      constraint: constraint,
      source_table: "members",
      source_connection: connection
    )

    assert_equal 2, readings.length
    assert_equal ["tenant_z", "user_a"], readings.map(&:source_name)
    assert_equal ["tenant_id", "id"], readings.map(&:target_name)

    first_pair = readings[0]
    assert_equal :matching, first_pair.status
    assert_equal :equivalent_type, first_pair.reason
    assert_equal "integer", first_pair.source_effective_type
    assert_equal "integer", first_pair.target_effective_type

    second_pair = readings[1]
    assert_equal :mismatching, second_pair.status
    assert_equal :type_mismatch, second_pair.reason
    assert_equal "user_a", second_pair.source_name
    assert_equal "id", second_pair.target_name
    assert_equal "smallint", second_pair.source_type
    assert_equal "bigint", second_pair.target_type
  end

  def test_two_connections_keep_domain_evidence_separate
    constraint = Constraint.new(
      name: "same_named_tenant_fk",
      column: [:tenant_code, :user_tier],
      to_table: "tenants",
      primary_key: [:tenant_id, :id]
    )
    columns = {
      "members" => [
        Column.new(name: "tenant_code", sql_type: "tenant_id_domain"),
        Column.new(name: "user_tier", sql_type: "smallint")
      ],
      "tenants" => [
        Column.new(name: "tenant_id", sql_type: "integer"),
        Column.new(name: "id", sql_type: "bigint")
      ]
    }
    connection_a = CatalogConnection.new(
      adapter_name: "PostgreSQL",
      tables: columns,
      domain_definitions: {
        "tenant_id_domain" => {
          base_type: "integer",
          constraints: ["CHECK (VALUE > 0)"]
        }
      }
    )
    connection_b = CatalogConnection.new(
      adapter_name: "PostgreSQL",
      tables: columns,
      domain_definitions: {}
    )

    readings_a = Scanner.new.inspect(
      constraint: constraint,
      source_table: "members",
      source_connection: connection_a
    )
    readings_b = Scanner.new.inspect(
      constraint: constraint,
      source_table: "members",
      source_connection: connection_b
    )

    assert_equal :matching, readings_a[0].status
    assert_equal :equivalent_type, readings_a[0].reason
    assert_equal "integer", readings_a[0].source_effective_type
    assert_equal :mismatching, readings_a[1].status
    assert_equal :type_mismatch, readings_a[1].reason

    assert_equal :unverified, readings_b[0].status
    assert_equal :domain_evidence_missing, readings_b[0].reason
    assert_nil readings_b[0].source_effective_type
    assert_equal "tenant_id_domain", readings_b[0].source_type
    assert_equal "integer", readings_b[0].target_type

    assert_equal :mismatching, readings_b[1].status
    assert_equal :type_mismatch, readings_b[1].reason

    [readings_a, readings_b].each do |readings|
      readings.each do |pair|
        assert_same constraint, pair.constraint
        assert_equal "members", pair.source_table
        assert_equal "tenants", pair.target_table
        assert_instance_of Column, pair.source_column
        assert_instance_of Column, pair.target_column
      end
    end
    assert_same connection_a, readings_a[0].source_connection
    assert_same connection_a, readings_a[0].target_connection
    assert_same connection_b, readings_b[0].source_connection
    assert_same connection_b, readings_b[0].target_connection
  end

  def test_incomplete_declaration_locates_constraint_and_missing_information
    constraint = Constraint.new(
      name: "missing_target_column_fk",
      column: [:source_a, :source_b],
      to_table: "targets",
      primary_key: [:target_id]
    )
    connection = CatalogConnection.new(
      adapter_name: "SQLite",
      tables: {
        "sources" => [
          Column.new(name: "source_a", sql_type: "integer"),
          Column.new(name: "source_b", sql_type: "integer")
        ],
        "targets" => [Column.new(name: "target_id", sql_type: "integer")]
      }
    )

    readings = Scanner.new.inspect(
      constraint: constraint,
      source_table: "sources",
      source_connection: connection
    )

    assert_equal 2, readings.length
    assert_equal :matching, readings[0].status

    incomplete = readings[1]
    assert_equal :incomplete, incomplete.status
    assert_equal :constraint_columns_incomplete, incomplete.reason
    assert_equal "source_b", incomplete.source_name
    assert_nil incomplete.target_name
    assert_same constraint, incomplete.constraint
    assert_equal "missing_target_column_fk", incomplete.constraint_name
    assert_includes incomplete.evidence_description, "missing target column at position 2"
  end

  def test_transient_catalog_gap_is_recovered_by_next_complete_read
    connection = CatalogConnection.new(
      adapter_name: "SQLite",
      tables: {
        "sources" => [],
        "targets" => [Column.new(name: "id", sql_type: "bigint")]
      }
    )
    constraint = Constraint.new(
      name: "transient_gap_fk",
      column: [:source_id],
      to_table: "targets",
      primary_key: [:id]
    )
    scanner = Scanner.new

    first = scanner.inspect(
      constraint: constraint,
      source_table: "sources",
      source_connection: connection
    ).first
    assert_equal :unverified, first.status
    assert_equal :column_definition_unavailable, first.reason
    assert_nil first.source_column

    connection.tables["sources"] = [Column.new(name: "source_id", sql_type: "integer")]
    connection.tables["targets"] = [Column.new(name: "id", sql_type: "integer")]

    second = scanner.inspect(
      constraint: constraint,
      source_table: "sources",
      source_connection: connection
    ).first
    assert_equal :matching, second.status
    assert_equal :same_reported_type, second.reason
  end

  def test_detector_scan_coexists_and_reports_only_confirmed_mismatches
    io = StringIO.new
    detector = Detector.new(
      config: nil,
      logger: ActiveRecordDoctor::Logger::Dummy.new,
      io: io
    )

    catalog = {
      ["members", "tenant_z"] => Column.new(name: "tenant_z", sql_type: "int4"),
      ["members", "user_a"] => Column.new(name: "user_a", sql_type: "smallint"),
      ["users", "tenant_id"] => Column.new(name: "tenant_id", sql_type: "integer"),
      ["users", "id"] => Column.new(name: "id", sql_type: "bigint"),
      ["members", "tenant_code"] => Column.new(name: "tenant_code", sql_type: "tenant_id_domain"),
      ["members", "user_tier"] => Column.new(name: "user_tier", sql_type: "smallint"),
      ["tenants", "tenant_id"] => Column.new(name: "tenant_id", sql_type: "integer"),
      ["tenants", "id"] => Column.new(name: "id", sql_type: "bigint"),
      ["members", "missing_a"] => Column.new(name: "missing_a", sql_type: "integer"),
      ["missing_targets", "missing_id"] => Column.new(name: "missing_id", sql_type: "integer")
    }
    links = [
      Constraint.new(
        name: "order_trap_fk",
        column: [:tenant_z, :user_a],
        to_table: "users",
        primary_key: [:tenant_id, :id]
      ),
      Constraint.new(
        name: "domain_evidence_fk",
        column: [:tenant_code, :user_tier],
        to_table: "tenants",
        primary_key: [:tenant_id, :id]
      ),
      Constraint.new(
        name: "incomplete_fk",
        column: [:missing_a, :missing_b],
        to_table: "missing_targets",
        primary_key: [:missing_id]
      )
    ]

    detector.define_singleton_method(:config) do |key|
      key == :enabled ? true : []
    end
    detector.define_singleton_method(:each_table) do |except:, &block|
      block.call("members")
    end
    detector.define_singleton_method(:each_foreign_key) do |_table, &block|
      links.each { |link| block.call(link) }
    end
    detector.define_singleton_method(:safe_connection) { nil }
    detector.define_singleton_method(:column) do |table, name|
      catalog.fetch([table, name])
    end

    success = detector.run

    refute success
    lines = io.string.lines.map(&:strip)
    assert_equal 2, lines.length
    assert_equal(
      "members.user_a is a foreign key of type smallint and references users.id " \
        "of type bigint - foreign keys should be of the same type as the referenced column",
      lines[0]
    )
    assert_equal(
      "members.user_tier is a foreign key of type smallint and references tenants.id " \
        "of type bigint - foreign keys should be of the same type as the referenced column",
      lines[1]
    )

    statuses = detector.pair_readings.map do |pair|
      [pair.constraint_name, pair.source_name, pair.target_name, pair.status, pair.reason]
    end
    assert_includes statuses, ["order_trap_fk", "tenant_z", "tenant_id", :matching, :equivalent_type]
    assert_includes statuses, ["order_trap_fk", "user_a", "id", :mismatching, :type_mismatch]
    assert_includes statuses, ["domain_evidence_fk", "tenant_code", "tenant_id", :unverified, :domain_evidence_missing]
    assert_includes statuses, ["domain_evidence_fk", "user_tier", "id", :mismatching, :type_mismatch]
    assert_includes statuses, ["incomplete_fk", "missing_b", nil, :incomplete, :constraint_columns_incomplete]
  end
end
