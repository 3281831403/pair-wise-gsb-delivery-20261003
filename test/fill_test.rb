require_relative "../lib/pgslice"
require "minitest/autorun"
require "date"

class FillTest < Minitest::Test
  TenantKey = Struct.new(:tenant_id, :record_id) do
    def to_key
      PgSlice::Fill::Key.new([tenant_id, record_id])
    end
  end

  class FakeTable
    attr_reader :name

    def initialize(name)
      @name = name
    end

    def quote_table
      "\"public\".\"#{name}\""
    end

    def to_s
      "public.#{name}"
    end

    def max_id(*)
      raise "must not infer progress from destination"
    end
  end

  class FakeSource < FakeTable
    attr_reader :calls

    def initialize(name, rows, conditions)
      super(name)
      @rows = rows
      @conditions = conditions
      @calls = []
    end

    def matching
      @rows.keys.select do |key|
        row = @rows[key]
        row[:created_at] >= @conditions.starting_time &&
          row[:created_at] < @conditions.ending_time &&
          row[:visible]
      end.sort
    end

    def composite_key_bounds(primary_key, conditions)
      @calls << [:bounds, primary_key, conditions.to_h]
      keys = matching
      [keys.first, keys.last]
    end

    def composite_key_window(primary_key, conditions, after:, limit:, upper_bound:)
      @calls << [:window, primary_key, conditions.to_h, after&.to_a, limit, upper_bound&.to_a]
      matching.select do |key|
        (after.nil? || key > after) && (upper_bound.nil? || key <= upper_bound)
      end.first(limit)
    end

    def max_id(column)
      @rows.keys.map { |key| key.values.first }.max
    end

    def min_id(*)
      1
    end
  end

  class FakeDestination < FakeTable
    attr_reader :inserted, :statements

    def initialize(name, fail_on: nil)
      super(name)
      @inserted = []
      @statements = []
      @fail_on = fail_on
    end

    def max_id(column, where: nil, below: nil)
      @inserted.map { |key| key.values.first }.max || 0
    end
  end

  class FakeExecutor
    attr_reader :statements, :logged

    def initialize(destination)
      @destination = destination
      @statements = []
      @logged = []
      @sleeps = []
    end

    def write(statement)
      key = statement.range.begin
      if @destination.instance_variable_get(:@fail_on) == key
        raise RuntimeError, "boom while writing #{key}"
      end
      @statements << statement
      @destination.inserted << key
    end

    def log_nothing
      @logged << "/* nothing to fill */"
    end

    def quote_ident(value)
      PG::Connection.quote_ident(value)
    end

    def sql_date(time, cast)
      "'#{time.strftime(cast == "timestamptz" ? "%Y-%m-%d %H:%M:%S UTC" : "%Y-%m-%d")}'::#{cast}"
    end

    def escape_literal(value)
      value.is_a?(Numeric) ? value.to_s : "'#{value}'"
    end

    def dry_run?
      false
    end

    def sleep(seconds)
      @sleeps ||= []
      @sleeps << seconds
    end
  end

  def test_composite_key_orders_inside_shared_prefix
    keys = [TenantKey.new(2, 1), TenantKey.new(1, 5), TenantKey.new(1, 2)].map(&:to_key)
    assert_equal [[1, 2], [1, 5], [2, 1]], keys.sort.map(&:to_a)
  end

  def test_composite_backfill_resumes_from_confirmed_key_with_current_conditions
    conditions = build_conditions
    rows = build_rows
    primary_key = %w[tenant_id record_id]

    source = FakeSource.new("orders_retired", rows, conditions)
    destination = FakeDestination.new("orders", fail_on: PgSlice::Fill::Key.new([1, 5]))
    executor = FakeExecutor.new(destination)

    plan = PgSlice::Fill::CompositePlan.new(
      source: source,
      dest: destination,
      columns: %w[tenant_id record_id amount created_at visible],
      primary_key: primary_key,
      conditions: conditions,
      batch_size: 3,
      sleep_time: 0,
      executor: executor
    )

    error = assert_raises(RuntimeError) do
      plan.run
    end
    assert_includes error.message, "(1, 5)"

    # only the first row of the batch was actually persisted
    progress_before = plan.progress
    assert_equal [[1, 2]], destination.inserted.map(&:to_a)
    assert_equal [1, 2], progress_before.confirmed_key.to_a
    assert_equal [1, 2], progress_before.snapshot_min.to_a
    assert_equal [2, 1], progress_before.snapshot_max.to_a
    assert_equal [], progress_before.batches

    # rerun with a fresh plan, starting strictly after the confirmed key.
    # conditions are rebuilt for the new run rather than copied from progress.
    rerun_conditions = build_conditions
    resume_source = FakeSource.new("orders_retired", rows, rerun_conditions)
    resume_destination = FakeDestination.new("orders")
    resume_destination.inserted.concat(destination.inserted)
    resume_executor = FakeExecutor.new(resume_destination)

    resume_plan = PgSlice::Fill::CompositePlan.new(
      source: resume_source,
      dest: resume_destination,
      columns: %w[tenant_id record_id amount created_at visible],
      primary_key: primary_key,
      conditions: rerun_conditions,
      batch_size: 3,
      sleep_time: 0,
      executor: resume_executor,
      resume_key: progress_before.confirmed_key
    )

    progress_after = resume_plan.run

    assert_equal [[1, 2], [1, 5], [2, 1]], resume_destination.inserted.map(&:to_a)
    assert_equal [2, 1], progress_after.confirmed_key.to_a
    batch = progress_after.batches.first
    assert_equal [1, 5], batch["from"]
    assert_equal [2, 1], batch["to"]
    assert progress_after.complete?

    window_call = resume_source.calls.find { |call| call[0] == :window }
    assert_equal [1, 2], window_call[3]

    all_statements = executor.statements + resume_executor.statements
    all_statements.each do |statement|
      assert_includes statement.sql, "\"created_at\" >= '2026-01-01'::date"
      assert_includes statement.sql, "\"created_at\" < '2026-02-01'::date"
      assert_includes statement.sql, "visible = true"
    end

    first_insert = executor.statements.first
    assert_equal :insert, first_insert.kind
    assert_includes first_insert.sql, "\"tenant_id\", \"record_id\""
    assert_includes first_insert.sql, "(\"tenant_id\", \"record_id\") = ($1, $2)"
    assert_equal [1, 2], first_insert.binds
    assert_equal [1, 2], first_insert.range.begin.to_a

    payload = JSON.parse(progress_after.to_json)
    assert_equal [1, 2], payload["snapshot"]["min"]
    assert_equal [2, 1], payload["snapshot"]["max"]
    assert_equal [2, 1], payload["resume_key"]
    assert_equal "visible = true", payload["conditions"]["where"]
  end

  def test_composite_backfill_ignores_destination_only_max_key
    conditions = build_conditions
    rows = build_rows
    destination = FakeDestination.new("orders")
    # destination already holds a newer row that does not exist in the source
    destination.inserted << PgSlice::Fill::Key.new([9, 9])
    executor = FakeExecutor.new(destination)

    progress = PgSlice::Fill::CompositePlan.new(
      source: FakeSource.new("orders_retired", rows, conditions),
      dest: destination,
      columns: %w[tenant_id record_id amount created_at visible],
      primary_key: %w[tenant_id record_id],
      conditions: conditions,
      batch_size: 2,
      sleep_time: 0,
      executor: executor
    ).run

    assert_equal [[9, 9], [1, 2], [1, 5], [2, 1]], destination.inserted.map(&:to_a)
    assert_equal [2, 1], progress.confirmed_key.to_a
  end

  def test_numeric_plan_keeps_original_range_sql_and_start_option
    conditions = PgSlice::Fill::Conditions.new(where: "visible = true")
    rows = (1..25).to_h { |id| [PgSlice::Fill::Key.new([id]), { id: id }] }
    source = FakeSource.new("posts", rows, conditions)
    destination = FakeDestination.new("posts_intermediate")
    executor = FakeExecutor.new(destination)

    progress = PgSlice::Fill::NumericPlan.new(
      source: source,
      dest: destination,
      columns: %w[id body visible],
      primary_key: %w[id],
      conditions: conditions,
      batch_size: 10,
      sleep_time: 0,
      executor: executor,
      start_id: 5,
      swapped: false
    ).run

    assert_equal 2, executor.statements.length
    first = executor.statements.first
    assert_equal [], first.binds
    assert_includes first.sql, "/* 1 of 2 */"
    assert_includes first.sql, "\"id\" > 5 AND \"id\" <= 15"
    assert_includes first.sql, "visible = true"
    assert_equal [25], progress.snapshot_max.to_a
    assert_equal [25], progress.confirmed_key.to_a
  end

  def test_numeric_plan_surfaces_undefined_function_for_non_numeric_keys
    conditions = PgSlice::Fill::Conditions.new
    failing_source = Object.new
    def failing_source.max_id(*)
      raise PG::UndefinedFunction, "operator does not exist"
    end

    assert_raises(PG::UndefinedFunction) do
      PgSlice::Fill::NumericPlan.new(
        source: failing_source,
        dest: FakeDestination.new("posts_intermediate"),
        columns: %w[id],
        primary_key: %w[id],
        conditions: conditions,
        batch_size: 10,
        sleep_time: 0,
        executor: FakeExecutor.new(FakeDestination.new("posts_intermediate"))
      ).run
    end
  end

  private

  def build_conditions
    PgSlice::Fill::Conditions.new(
      time_field: "created_at",
      time_cast: "date",
      starting_time: Date.new(2026, 1, 1),
      ending_time: Date.new(2026, 2, 1),
      where: "visible = true"
    )
  end

  def build_rows
    {
      PgSlice::Fill::Key.new([1, 2]) => { created_at: Date.new(2026, 1, 10), visible: true },
      PgSlice::Fill::Key.new([1, 5]) => { created_at: Date.new(2026, 1, 11), visible: true },
      PgSlice::Fill::Key.new([2, 1]) => { created_at: Date.new(2026, 1, 12), visible: true }
    }
  end
end
