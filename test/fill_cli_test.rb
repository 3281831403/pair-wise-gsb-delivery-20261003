require_relative "../lib/pgslice"
require "minitest/autorun"

class FillCliTest < Minitest::Test
  ORIGINAL_EXECUTOR = PgSlice::Fill::Executor

  class StubTable
    attr_reader :name

    def initialize(name, primary_key)
      @name = name
      @primary_key = primary_key
    end

    def primary_key
      @primary_key
    end

    def columns
      %w[tenant_id record_id amount]
    end

    def quote_table
      "\"public\".\"#{name}\""
    end

    def to_s
      "public.#{name}"
    end

    def intermediate_table
      StubTable.new("#{name}_intermediate", @primary_key)
    end

    def trigger_name
      "orders_insert_trigger"
    end

    def exists?
      true
    end

    def fetch_settings(*)
      [nil, nil, "date", false, true, 3]
    end

    def max_id(*)
      0
    end

    def min_id(*)
      nil
    end

    def composite_key_bounds(*)
      [PgSlice::Fill::Key.new([1, 2]), PgSlice::Fill::Key.new([1, 5])]
    end

    def composite_key_window(*)
      [PgSlice::Fill::Key.new([1, 2]), PgSlice::Fill::Key.new([1, 5])]
    end
  end

  class RecordingExecutor
    attr_reader :written

    def initialize
      @written = []
    end

    def write(statement)
      @written << statement
    end

    def log_nothing
    end

    def quote_ident(value)
      PG::Connection.quote_ident(value)
    end

    def sql_date(time, cast)
      "'#{time.iso8601}'::#{cast}"
    end

    def escape_literal(value)
      value.is_a?(Numeric) ? value.to_s : "'#{value}'"
    end

    def dry_run?
      false
    end

    def sleep(*)
    end
  end

  module Stubs
    attr_reader :stub_tables, :stub_logs, :stub_executor

    def initialize(*args)
      super
      @stub_logs = []
      @stub_executor = RecordingExecutor.new
      @stub_tables = FillCliTest.registry.dup
    end

    def create_table(name)
      @stub_tables.fetch(name.split(".").last)
    end

    def assert_table(*)
    end

    def log_sql(message)
      @stub_logs << message if message
    end

  end

  class << self
    attr_accessor :registry
  end

  def setup
    PgSlice::CLI.exit_on_failure = false
    self.class.registry = {
      "orders" => StubTable.new("orders", %w[tenant_id record_id]),
      "orders_intermediate" => StubTable.new("orders_intermediate", %w[tenant_id record_id])
    }

    @recording_executor_class = Class.new do
      def initialize(runner)
        @runner = runner
      end

      def method_missing(name, *args, &block)
        @runner.stub_executor.send(name, *args, &block)
      end

      def respond_to_missing?(name, include_private = false)
        @runner.stub_executor.respond_to?(name, include_private) || super
      end
    end

    PgSlice::CLI.prepend(Stubs)
    PgSlice::Fill.send(:remove_const, :Executor)
    PgSlice::Fill.const_set(:Executor, @recording_executor_class)
  end

  def teardown
    PgSlice::Fill.send(:remove_const, :Executor)
    PgSlice::Fill.const_set(:Executor, ORIGINAL_EXECUTOR)
  end

  def test_fill_routes_composite_primary_keys_to_the_composite_plan
    cli, = run_cli("fill", "orders", "--batch-size", "2", "--where", "amount > 0", "--progress")

    progress = JSON.parse(cli.stub_logs.find { |message| message.start_with?("{") })
    assert_equal %w[tenant_id record_id], progress["primary_key"]
    assert_equal [1, 2], progress["snapshot"]["min"]
    assert_equal [1, 5], progress["snapshot"]["max"]
    assert_equal "amount > 0", progress["conditions"]["where"]
    assert_equal "/* resume key: 1,5 */", cli.stub_logs.find { |message| message.start_with?("/* resume key") }

    statements = cli.stub_executor.written
    assert_equal 2, statements.length
    assert_includes statements.first.sql, "(\"tenant_id\", \"record_id\") = ($1, $2)"
    assert_includes statements.first.sql, "amount > 0"
    assert_equal [1, 2], statements.first.binds
  end

  def test_start_is_rejected_for_composite_primary_keys
    _cli, _stdout, stderr = run_cli("fill", "orders", "--start", "10")
    assert_includes stderr, "--start only supports numeric primary keys"
  end

  def test_resume_key_part_count_is_validated
    _cli, _stdout, stderr = run_cli("fill", "orders", "--resume", "1")
    assert_includes stderr, "Resume key must have 2 parts"
  end

  def test_numeric_primary_keys_keep_numeric_options
    numeric_table = StubTable.new("posts", %w[id])
    def numeric_table.max_id(*)
      12
    end
    self.class.registry = { "posts" => numeric_table, "posts_intermediate" => numeric_table }

    cli, = run_cli("fill", "posts", "--start", "7", "--batch-size", "10")
    statement = cli.stub_executor.written.first
    assert_includes statement.sql, "\"id\" > 7 AND \"id\" <= 17"
  end

  private

  def run_cli(*args)
    stdout, stderr = capture_io { PgSlice::CLI.start(args) }
    [PgSlice::CLI.instance, stdout, stderr]
  end
end
