require_relative "../lib/pgslice"
require "minitest/autorun"
require "date"

class FillTableTest < Minitest::Test
  class CapturingTable < PgSlice::Table
    attr_reader :queries

    def initialize(schema, name)
      super
      @queries = []
    end

    def execute(query, params = [])
      @queries << [query, params]
      query_rows(query)
    end

    private

    def query_rows(query)
      if query.include?("ORDER BY") && query.include?("DESC")
        [{ "key" => "(2,1)" }]
      elsif query.include?("ORDER BY")
        [{ "key" => "(1,2)" }]
      else
        []
      end
    end
  end

  class FakeRunner
    def quote_ident(value)
      PG::Connection.quote_ident(value)
    end

    def quote(value)
      value.is_a?(Numeric) ? value.to_s : "'#{value}'"
    end

    def sql_date(time, cast)
      "'#{time.strftime("%Y-%m-%d")}'::#{cast}"
    end

    def abort(message)
      raise message
    end
  end

  def setup
    @previous_instance = PgSlice::CLI.instance
    PgSlice::CLI.instance = FakeRunner.new
  end

  def teardown
    PgSlice::CLI.instance = @previous_instance
  end

  def test_composite_key_bounds_apply_partition_boundary_and_filter
    table = CapturingTable.new("public", "orders")
    conditions = PgSlice::Fill::Conditions.new(
      time_field: "created_at",
      time_cast: "date",
      starting_time: Date.new(2026, 1, 1),
      ending_time: Date.new(2026, 2, 1),
      where: "visible = true"
    )

    min_key, max_key = table.composite_key_bounds(%w[tenant_id record_id], conditions)

    assert_equal [1, 2], min_key.to_a
    assert_equal [2, 1], max_key.to_a

    min_query, min_params = table.queries.first
    assert_equal [], min_params
    assert_includes min_query, '("tenant_id", "record_id") AS key'
    assert_includes min_query, '"created_at" >= \'2026-01-01\'::date'
    assert_includes min_query, '"created_at" < \'2026-02-01\'::date'
    assert_includes min_query, "visible = true"
    assert_includes min_query, "ASC LIMIT 1"

    max_query = table.queries.last.first
    assert_includes max_query, "DESC LIMIT 1"
  end

  def test_composite_key_window_uses_row_value_comparison_with_renumbered_binds
    table = CapturingTable.new("public", "orders")
    conditions = PgSlice::Fill::Conditions.new(where: "visible = true")

    keys = table.composite_key_window(
      %w[tenant_id record_id],
      conditions,
      after: PgSlice::Fill::Key.new([1, 2]),
      limit: 3,
      upper_bound: PgSlice::Fill::Key.new([9, 9])
    )

    assert_equal [[1, 2]], keys.map(&:to_a)

    query, params = table.queries.last
    assert_includes query, '("tenant_id", "record_id") > ($1, $2)'
    assert_includes query, '("tenant_id", "record_id") <= ($3, $4)'
    assert_includes query, "ORDER BY (\"tenant_id\", \"record_id\") ASC LIMIT $5"
    assert_includes query, "visible = true"
    assert_equal [1, 2, 9, 9, 3], params
  end

  def test_empty_snapshot_returns_nil_bounds
    table = PgSlice::Table.new("public", "orders")
    def table.execute(*)
      []
    end

    min_key, max_key = table.composite_key_bounds(
      %w[tenant_id record_id],
      PgSlice::Fill::Conditions.new
    )

    assert_nil min_key
    assert_nil max_key
  end
end
