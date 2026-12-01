require_relative "test_helper"

class ForeignKeyResumeTest < Minitest::Test
  def setup
    StrongMigrations.safe_by_default = true
  end

  def teardown
    StrongMigrations.safe_by_default = false

    remove_foreign_key(:users, foreign_key_name(:users, column: :order_id))
    remove_foreign_key(:users, "fk_orders")
    remove_foreign_key(:users, "fk_normalized")
    remove_foreign_key(:composite_users, "fk_composite")
    connection.drop_table(:composite_users, if_exists: true)
    connection.drop_table(:composite_orders, if_exists: true)
  end

  def test_resumes_by_validation_only
    skip unless postgresql?

    connection.add_foreign_key(:users, :orders, validate: false)

    statements = capture_statements do
      migrate AddForeignKey
    end

    foreign_key = find_foreign_key(:users, foreign_key_name(:users, column: :order_id))
    assert foreign_key.options[:validate]
    assert statements.any? { |statement| statement.match?(/VALIDATE CONSTRAINT/i) }
    refute statements.any? { |statement| statement.match?(/ADD CONSTRAINT/i) }
  end

  def test_resumes_after_validation_is_rolled_back
    skip unless postgresql?

    connection.add_foreign_key(:users, :orders, validate: false)

    connection.transaction do
      connection.validate_foreign_key(:users, :orders)
      raise ActiveRecord::Rollback
    end

    refute find_foreign_key(:users, foreign_key_name(:users, column: :order_id)).options[:validate]

    statements = capture_statements do
      migrate AddForeignKey
    end

    foreign_key = find_foreign_key(:users, foreign_key_name(:users, column: :order_id))
    assert foreign_key.options[:validate]
    assert statements.any? { |statement| statement.match?(/VALIDATE CONSTRAINT/i) }
    refute statements.any? { |statement| statement.match?(/ADD CONSTRAINT/i) }
  end

  def test_resumes_after_validation_times_out
    skip unless postgresql?

    connection.add_foreign_key(:users, :orders, validate: false)

    pool = ActiveRecord::Base.connection_pool
    locker = pool.checkout
    begin
      locker.execute("BEGIN")
      locker.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")

      with_lock_timeout(0.1) do
        error = assert_raises(StandardError) do
          migrate AddForeignKey
        end
        assert_match(/lock|timeout/i, error.message)
      end
    ensure
      begin
        locker.execute("ROLLBACK")
      rescue StandardError
      end
      pool.checkin(locker)
    end

    refute find_foreign_key(:users, foreign_key_name(:users, column: :order_id)).options[:validate]

    statements = capture_statements do
      migrate AddForeignKey
    end

    foreign_key = find_foreign_key(:users, foreign_key_name(:users, column: :order_id))
    assert foreign_key.options[:validate]
    assert statements.any? { |statement| statement.match?(/VALIDATE CONSTRAINT/i) }
  end

  def test_conflicting_action_reported_before_changes
    skip unless postgresql?

    connection.add_foreign_key(:users, :orders, name: "fk_orders", on_delete: :cascade, validate: false)

    statements = capture_statements do
      error = assert_raises(StrongMigrations::UnsafeMigration) do
        migrate AddForeignKeyNamed
      end
      assert_match(/already exists with a different definition/, error.message)
      assert_match(/on_delete: expected nil, found :cascade/, error.message)
    end

    foreign_key = find_foreign_key(:users, "fk_orders")
    assert_equal :cascade, foreign_key.on_delete
    refute foreign_key.options[:validate]
    assert_empty statements.grep(/ALTER TABLE|ADD CONSTRAINT|VALIDATE CONSTRAINT|DROP CONSTRAINT/i)
  end

  def test_conflicting_column_order_reported_before_changes
    skip unless postgresql?

    create_composite_tables
    connection.add_foreign_key(
      :composite_users,
      :composite_orders,
      column: [:order_user_id, :order_shop_id],
      primary_key: [:user_id, :shop_id],
      name: "fk_composite",
      validate: false
    )

    statements = capture_statements do
      error = assert_raises(StrongMigrations::UnsafeMigration) do
        migrate AddForeignKeyComposite
      end
      assert_match(/already exists with a different definition/, error.message)
      assert_match(/column: expected \["order_shop_id", "order_user_id"\], found \["order_user_id", "order_shop_id"\]/, error.message)
    end

    foreign_key = find_foreign_key(:composite_users, "fk_composite")
    assert_equal ["order_user_id", "order_shop_id"], foreign_key.column
    refute foreign_key.options[:validate]
    assert_empty statements.grep(/ALTER TABLE|ADD CONSTRAINT|VALIDATE CONSTRAINT|DROP CONSTRAINT/i)
  end

  def test_equivalent_validated_foreign_key_has_no_writes
    skip unless postgresql?

    connection.execute(<<~SQL)
      ALTER TABLE users ADD CONSTRAINT fk_normalized
        FOREIGN KEY (order_id) REFERENCES orders (id)
        MATCH SIMPLE ON UPDATE RESTRICT ON DELETE SET NULL
        DEFERRABLE INITIALLY IMMEDIATE
    SQL

    statements = capture_statements do
      migrate AddForeignKeyNormalized
    end

    foreign_key = find_foreign_key(:users, "fk_normalized")
    assert foreign_key.options[:validate]
    assert_equal :nullify, foreign_key.on_delete
    assert_equal :restrict, foreign_key.on_update
    assert_equal :immediate, foreign_key.deferrable
    assert_empty statements.grep(/ALTER TABLE|ADD CONSTRAINT|VALIDATE CONSTRAINT|DROP CONSTRAINT/i)
  end

  private

  def connection
    ActiveRecord::Base.connection
  end

  def foreign_key_name(table, **options)
    connection.send(:foreign_key_name, table, options)
  end

  def find_foreign_key(table, name)
    connection.foreign_keys(table).find { |foreign_key| foreign_key.name == name }
  end

  def remove_foreign_key(table, name)
    return unless connection.data_source_exists?(table)
    return unless find_foreign_key(table, name)

    connection.remove_foreign_key(table, name: name)
  end

  def create_composite_tables
    connection.drop_table(:composite_users, if_exists: true)
    connection.drop_table(:composite_orders, if_exists: true)
    connection.create_table(:composite_orders, id: false) do |t|
      t.integer :shop_id
      t.integer :user_id
      t.index [:user_id, :shop_id], unique: true
    end
    connection.create_table(:composite_users) do |t|
      t.integer :order_shop_id
      t.integer :order_user_id
    end
  end
end
