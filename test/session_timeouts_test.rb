require "minitest/autorun"
require "active_record"
require "active_support/core_ext/numeric/time"
require_relative "../lib/strong_migrations"

# Active Support on_load hooks have already run, so wire the migration
# integration up manually (this file does not load test_helper.rb)
ActiveRecord::Migration.prepend(StrongMigrations::Migration)

module Rails
  class << self
    attr_accessor :env
  end
end unless defined?(Rails)
Rails.env = ActiveSupport::StringInquirer.new("test")

# A physical database session. Every SET and DDL is recorded here so tests
# can assert which session actually received each statement.
class FakeSession
  attr_reader :id, :log
  attr_accessor :fail_next_set

  def initialize(id)
    @id = id
    @log = []
    @fail_next_set = false
  end

  def execute(sql)
    if @fail_next_set && sql.start_with?("SET ")
      @fail_next_set = false
      raise ActiveRecord::StatementInvalid, "SET failed on session #{@id}"
    end

    @log << sql
  end

  def select_all(sql)
    execute(sql)

    case sql
    when "SHOW server_version_num"
      [{"server_version_num" => "170000"}]
    else
      []
    end
  end

  def quote(value)
    "'#{value}'"
  end

  def quote_table_name(name)
    "\"#{name}\""
  end

  def sets
    @log.grep(/\ASET /)
  end

  def ddls
    @log.grep(/\ADDL /)
  end
end

# Stays the same Ruby object for the whole migration (like a checked-out
# Active Record adapter) while the pool can swap the physical session
# underneath it via +switch_to+.
class FakeAdapter
  attr_reader :pool

  def initialize(sessions, pool)
    @sessions = sessions
    @current = sessions.first
    @pool = pool
    @ddl_count = 0
    @after_ddl = nil
  end

  def switch_to(id)
    @current = @sessions.find { |session| session.id == id }
  end

  # simulates the pool swapping the physical session after a statement
  def after_ddl(&block)
    @after_ddl = block
  end

  def adapter_name
    "PostgreSQL"
  end

  def raw_connection
    @current
  end

  def open_transactions
    0
  end

  def begin_db_transaction
  end

  def commit_db_transaction
  end

  def rollback_db_transaction
  end

  def revert
    yield
  end

  def method_missing(method, *args, **options, &block)
    ddl = method == :execute && args.first.to_s.start_with?("DDL ")
    @ddl_count += 1 if ddl
    result = @current.public_send(method, *args, **options, &block)
    @after_ddl.call(@ddl_count, self) if ddl && @after_ddl
    result
  end

  def respond_to_missing?(method, include_private = false)
    @current.respond_to?(method, include_private) || super
  end
end

class FakeDbConfig
  attr_reader :name

  def initialize(name)
    @name = name
  end
end

class FakePool
  attr_reader :db_config

  def initialize(name)
    @db_config = FakeDbConfig.new(name)
  end
end

class SessionTimeoutsMigration < ActiveRecord::Migration[8.1]
  def change
    safety_assured { execute "DDL 1" }
    safety_assured { execute "DDL 2" }
    safety_assured { execute "DDL 3" }
  end
end

class SessionTimeoutsTest < Minitest::Test
  def setup
    StrongMigrations.statement_timeout = 1.hour
    StrongMigrations.lock_timeout = 10.seconds
  end

  def teardown
    StrongMigrations.statement_timeout = nil
    StrongMigrations.lock_timeout = nil
    StrongMigrations.transaction_timeout = nil
  end

  def test_timeouts_reused_within_session_and_reapplied_after_switch
    session_a, session_b, adapter = build_sessions
    migration = build_migration(adapter)

    # same wrapper object, but the third DDL runs on a new physical session
    adapter.after_ddl { |count, conn| conn.switch_to(:B) if count == 2 }
    migration.exec_migration(adapter, :up)

    assert_equal ["SET statement_timeout TO '3600000'", "SET lock_timeout TO '10000'"], session_a.sets
    assert_equal ["DDL 1", "DDL 2"], session_a.ddls

    assert_equal ["SET statement_timeout TO '3600000'", "SET lock_timeout TO '10000'"], session_b.sets
    assert_equal ["DDL 3"], session_b.ddls
  end

  def test_failed_set_is_not_registered_and_retries_do_not_use_other_session
    session_a, session_b, adapter = build_sessions
    migration = build_migration(adapter)
    checker = migration.send(:strong_migrations_checker)

    session_b.fail_next_set = true
    # A gets initialized on the first DDL, then the pool switches to B
    adapter.after_ddl { |count, conn| conn.switch_to(:B) if count == 1 }

    error = assert_raises(ActiveRecord::StatementInvalid) do
      migration.exec_migration(adapter, :up)
    end
    assert_match "SET failed on session B", error.message

    # the failed SET is neither applied to B nor registered as initialized,
    # even though A already has working timeouts
    assert_empty session_b.sets
    assert_empty session_b.ddls
    assert_equal session_a, checker.instance_variable_get(:@timeouts_session)
    assert_equal ["SET statement_timeout TO '3600000'", "SET lock_timeout TO '10000'"], session_a.sets
    assert_equal ["DDL 1"], session_a.ddls

    # same physical session is checked out again, this time successfully
    session_b.fail_next_set = false
    migration.exec_migration(adapter, :up)

    # A's settings must never count as initialized for B, so B gets its own
    assert_equal [
      "SET statement_timeout TO '3600000'",
      "SET lock_timeout TO '10000'"
    ], session_b.sets
    assert_equal ["DDL 1", "DDL 2", "DDL 3"], session_b.ddls
    assert_equal session_b, checker.instance_variable_get(:@timeouts_session)
  end

  def test_rolled_back_session_settings_are_reapplied
    session_a, _session_b, adapter = build_sessions
    migration = build_migration(adapter)
    checker = migration.send(:strong_migrations_checker)

    # a rolled back DDL transaction undoes session-local SETs,
    # which the migrator reflects by resetting the checker
    adapter.after_ddl { |count, _conn| checker.reset if count == 2 }
    migration.exec_migration(adapter, :up)

    assert_equal [
      "SET statement_timeout TO '3600000'",
      "SET lock_timeout TO '10000'",
      "SET statement_timeout TO '3600000'",
      "SET lock_timeout TO '10000'"
    ], session_a.sets
    assert_equal ["DDL 1", "DDL 2", "DDL 3"], session_a.ddls
  end

  def test_successful_session_skips_sets_on_next_migration
    session_a, _session_b, adapter = build_sessions
    migration = build_migration(adapter)

    migration.exec_migration(adapter, :up)
    migration.exec_migration(adapter, :down)

    assert_equal [
      "SET statement_timeout TO '3600000'",
      "SET lock_timeout TO '10000'"
    ], session_a.sets
    assert_equal ["DDL 1", "DDL 2", "DDL 3"] * 2, session_a.ddls
  end

  def test_transaction_timeout_is_also_scoped_to_session
    StrongMigrations.transaction_timeout = 2.hours
    session_a, session_b, adapter = build_sessions
    migration = build_migration(adapter)
    checker = migration.send(:strong_migrations_checker)

    checker.send(:set_transaction_timeout)
    checker.send(:set_transaction_timeout)
    adapter.switch_to(:B)
    checker.send(:set_transaction_timeout)

    assert_equal ["SET transaction_timeout TO '7200000'"], session_a.sets
    assert_equal ["SET transaction_timeout TO '7200000'"], session_b.sets
  end

  private

  def build_sessions
    sessions = [FakeSession.new(:A), FakeSession.new(:B)]
    pool = FakePool.new("primary")
    adapter = FakeAdapter.new(sessions, pool)
    [sessions.first, sessions.last, adapter]
  end

  def build_migration(adapter)
    migration = SessionTimeoutsMigration.new
    migration.version = 123
    # the wrapper object never changes even when the session is swapped
    migration.define_singleton_method(:connection) { adapter }
    migration
  end
end
