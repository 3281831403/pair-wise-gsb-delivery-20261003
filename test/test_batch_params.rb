# frozen_string_literal: true

require "helper"

module SQLite3
  class TestBatchParams < SQLite3::TestCase
    def setup
      @db = SQLite3::Database.new(":memory:")
    end

    def teardown
      @db.close
    end

    def test_missing_named_bind_rolls_back_batch_and_reports_statement_and_parameter
      @db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, note TEXT)")
      sql = <<~SQL
        INSERT INTO items (name, note) VALUES (:name, :note);
        INSERT INTO items (name, note) VALUES (:name, :note);
        INSERT INTO items (name, note) VALUES (:name, :note);
      SQL

      error = assert_raise(SQLite3::BatchError) do
        @db.execute_batch_with_params(sql, [
          {name: "first", note: "one"},
          {name: "A;B", note: "two"},
          {name: "third"}
        ])
      end

      assert_equal 2, error.statement_index
      assert_equal 3, error.statement_number
      assert_equal 2, error.parameter_index
      assert_equal 2, error.results.size
      refute_predicate error, :committed?
      assert_empty @db.execute("SELECT name, note FROM items")
      refute_predicate @db, :transaction_active?
    end

    def test_each_statement_gets_its_own_binds_and_semicolon_text_stays_text
      @db.execute("CREATE TABLE items (id INTEGER PRIMARY KEY, name TEXT, note TEXT)")
      sql = <<~SQL
        INSERT INTO items (name, note) VALUES (:name, :note);
        INSERT INTO items (name, note) VALUES (:name, :note);
        INSERT INTO items (name, note) VALUES (:name, :note);
      SQL

      result = @db.execute_batch_with_params(sql, [
        {name: "first", note: "one"},
        {name: "A;B", note: "two"},
        {name: "third", note: "three"}
      ])

      assert_predicate result, :committed?
      assert_equal :committed, result.status
      assert_equal 3, result.size
      assert_equal [0, 1, 2], result.results.map(&:index)
      assert_equal [1, 1, 1], result.results.map(&:changes)
      assert_equal [["first", "one"], ["A;B", "two"], ["third", "three"]],
        @db.execute("SELECT name, note FROM items ORDER BY id")
    end

    def test_later_statements_can_depend_on_earlier_schema_changes_and_triggers
      sql = <<~SQL
        CREATE TABLE events (id INTEGER PRIMARY KEY, body TEXT);
        CREATE TRIGGER events_after_insert AFTER INSERT ON events BEGIN
          INSERT INTO events (body) VALUES (new.body || '-trigger');
          INSERT INTO events (body) VALUES ('semi;colon');
        END;
        INSERT INTO events (body) VALUES (:body);
        SELECT count(*) FROM events;
      SQL

      result = @db.execute_batch_with_params(sql, [nil, nil, {body: "A;B"}, nil])

      assert_predicate result, :committed?
      assert_equal 4, result.size
      assert_equal [3], result.last_result
      assert_equal [["A;B"], ["A;B-trigger"], ["semi;colon"]],
        @db.execute("SELECT body FROM events ORDER BY id")
    end

    def test_failure_inside_outer_transaction_rolls_back_only_batch_work
      @db.execute("CREATE TABLE items (name TEXT, note TEXT)")

      @db.transaction do
        @db.execute("INSERT INTO items VALUES (?, ?)", ["outside", "outer"])

        assert_raise(SQLite3::BatchError) do
          @db.execute_batch_with_params(
            "INSERT INTO items VALUES (:name, :note); INSERT INTO items VALUES (:name, :note);",
            [{name: "inside", note: "batch"}, {name: "missing"}]
          )
        end

        assert_predicate @db, :transaction_active?
        assert_equal [["outside", "outer"]], @db.execute("SELECT name, note FROM items")
      end

      refute_predicate @db, :transaction_active?
      assert_equal [["outside", "outer"]], @db.execute("SELECT name, note FROM items")
    end

    def test_success_inside_outer_transaction_releases_its_savepoint_only
      @db.execute("CREATE TABLE items (name TEXT)")

      @db.transaction do
        result = @db.execute_batch_with_params("INSERT INTO items VALUES (:name);", [{name: "inside"}])

        assert_predicate result, :released?
        refute_predicate result, :committed?
        assert_predicate @db, :transaction_active?
        assert_equal [["inside"]], @db.execute("SELECT name FROM items")
      end

      assert_equal [["inside"]], @db.execute("SELECT name FROM items")
    end

    def test_legacy_execute_batch_still_applies_one_global_bind_set
      @db.execute("CREATE TABLE items (value INTEGER)")

      @db.execute_batch(
        "INSERT INTO items VALUES (?); INSERT INTO items VALUES (?);",
        [7]
      )

      assert_equal [[7], [7]], @db.execute("SELECT value FROM items ORDER BY rowid")
    end
  end
end
