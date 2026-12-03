require "helper"

module SQLite3
  class TestStatementExecute < SQLite3::TestCase
    def setup
      @db = SQLite3::Database.new(":memory:")
      @db.execute_batch(
        "CREATE TABLE items (id integer PRIMARY KEY, number integer)"
      )
    end

    def teardown
      @db.close
    end

    def test_execute_insert
      ps = @db.prepare("INSERT INTO items (number) VALUES (:n)")
      ps.execute("n" => 10)
      assert_equal 1, @db.get_first_value("SELECT count(*) FROM items")
      ps.close
    end

    def test_execute_update
      @db.execute("INSERT INTO items (number) VALUES (?)", [10])

      ps = @db.prepare("UPDATE items SET number = :new WHERE number = :old")
      ps.execute("old" => 10, "new" => 20)
      assert_equal 20, @db.get_first_value("SELECT number FROM items")
      ps.close
    end

    def test_execute_delete
      @db.execute("INSERT INTO items (number) VALUES (?)", [20])
      ps = @db.prepare("DELETE FROM items WHERE number = :n")
      ps.execute("n" => 20)
      assert_equal 0, @db.get_first_value("SELECT count(*) FROM items")
      ps.close
    end

    def test_execute_keeps_an_active_result_set_independent
      @db.execute_batch("INSERT INTO items (number) VALUES (1), (2), (3)")
      calls = 0
      @db.create_function("tick", 1) do |function, number|
        calls += 1
        function.result = number
      end

      stmt = @db.prepare("SELECT tick(number) FROM items WHERE number >= ? ORDER BY number")
      first = stmt.execute(1)
      assert_equal 0, calls
      assert_equal [1], first.next

      second = stmt.execute(3)
      assert_equal [3], second.next
      assert_nil second.next
      second.close

      assert_predicate second, :closed?
      refute_predicate first, :closed?
      assert_equal [[2], [3]], first.to_a
      assert_equal 4, calls

      first.close
      assert_predicate stmt, :closed?
    ensure
      second&.close unless second&.closed?
      first&.close unless first&.closed?
      stmt&.close unless stmt&.closed?
    end

    def test_execute_parallel_releases_the_independent_statement_on_error
      @db.execute_batch("INSERT INTO items (number) VALUES (1), (2), (3)")

      stmt = @db.prepare("SELECT number FROM items WHERE number >= :start ORDER BY number")
      first = stmt.execute(start: 1)
      assert_equal [1], first.next

      assert_raises(SQLite3::Exception) do
        stmt.execute(start: 1, unknown: 4)
      end

      assert_equal [[2], [3]], first.to_a
      assert_equal [[1], [2], [3]], stmt.execute(1).to_a
      assert_equal [[2], [3]], stmt.execute(2).to_a
    ensure
      first&.close unless first&.closed?
      stmt&.close unless stmt&.closed?
    end

    def test_execute_parallel_creates_an_independent_statement
      @db.execute_batch("INSERT INTO items (number) VALUES (1), (2), (3)")

      stmt = @db.prepare("SELECT number FROM items WHERE number >= ? ORDER BY number")
      first = stmt.execute_parallel(1)
      second = stmt.execute_parallel(3)

      assert_equal [1], first.next
      assert_equal [3], second.next
      assert_equal [[2], [3]], first.to_a
      refute_predicate first, :closed?

      first.close
      assert_predicate first, :closed?
      refute_predicate second, :closed?
      refute_predicate stmt, :closed?
    ensure
      first&.close unless first&.closed?
      second&.close unless second&.closed?
      stmt&.close unless stmt&.closed?
    end
  end
end
