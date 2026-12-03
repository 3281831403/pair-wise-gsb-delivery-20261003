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

    def test_execute_with_template_falls_back_to_template_and_allows_null
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)

      assert_equal [[4, nil]], ps.execute_with_template!(a: 4, b: nil)
      assert_equal [[3, 7]], ps.execute_with_template!(b: 7)
      ps.close
    end

    def test_execute_with_template_rejects_unknown_parameter_and_recovers
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)

      assert_equal [[4, nil]], ps.execute_with_template!(a: 4, b: nil)

      error = assert_raises(SQLite3::Exception) do
        ps.execute_with_template!(a: 8, c: 1)
      end
      assert_match(/no such bind parameter/, error.message)

      # the failed call's override of :a must not leak into the next call
      assert_equal [[3, 7]], ps.execute_with_template!(b: 7)
      ps.close
    end

    def test_execute_with_template_rejects_out_of_range_position
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)

      assert_raises(SQLite3::Exception) do
        ps.execute_with_template!(1, 2, 3)
      end
      ps.close
    end

    def test_execute_with_template_duplicate_name_and_position
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)

      # same underlying parameter given by name and position with equal values is accepted
      assert_equal [[5, nil]], ps.execute_with_template!(a: 5, 1 => 5)

      # conflicting values raise
      assert_raises(ArgumentError) do
        ps.execute_with_template!(a: 5, 1 => 6)
      end
      ps.close
    end

    def test_bind_template_validates_keys
      ps = @db.prepare("SELECT :a, :b")

      assert_raises(SQLite3::Exception) { ps.bind_template(c: 1) }
      assert_raises(ArgumentError) { ps.bind_template(a: 5, 1 => 6) }
      assert_nothing_raised { ps.bind_template(a: 5, 1 => 5) }
      ps.close
    end

    def test_bind_template_survives_reset_and_clear_bindings
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)

      assert_equal [[3, nil]], ps.execute_with_template!
      ps.reset!
      assert_equal [[3, nil]], ps.execute_with_template!
      ps.clear_bindings!
      assert_equal [[3, nil]], ps.execute_with_template!
      ps.close
    end

    def test_clear_bind_template
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)
      ps.clear_bind_template!

      assert_equal [[nil, nil]], ps.execute_with_template!
      ps.close
    end

    def test_execute_with_template_does_not_disturb_plain_execute_semantics
      ps = @db.prepare("SELECT :a, :b")
      ps.bind_template(a: 3)

      ps.execute_with_template!(a: 4)
      # plain execute still reuses previously bound values as before
      ps.execute(b: 9)
      assert_equal [[4, 9]], ps.execute!.to_a
      ps.close
    end
  end
end
