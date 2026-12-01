# frozen_string_literal: true

require "fileutils"
require "tmpdir"
require "thread"

require "minitest/autorun"
require "active_record"
require "active_record/base"
require "sqlite3"
require "active_record/database_configurations"
require "active_record/connection_adapters/abstract/connection_handler"

require_relative "../lib/strong_migrations"

unless ActiveRecord::Migration.ancestors.include?(StrongMigrations::Migration)
  ActiveRecord::Migration.prepend(StrongMigrations::Migration)
end

class SafetyScopeTestError < StandardError; end

class ScopeMigration < ActiveRecord::Migration[ActiveRecord::VERSION::STRING.to_f]
  def self.name
    "ScopeMigration"
  end
end

class CrossConnectionChild < ScopeMigration
  class << self
    attr_accessor :target_connection
  end

  def connection
    self.class.target_connection || super
  end

  def change
    remove_column :widgets, :cross
  end
end

class DdlCounter
  DDL_PATTERN = /\A\s*(?:CREATE|DROP|ALTER)\b/i

  def initialize
    @mutex = Mutex.new
    @events = []
    @subscriber = ActiveSupport::Notifications.subscribe("sql.active_record") do |_name, _started, _finished, _id, payload|
      sql = payload[:sql].to_s
      next unless DDL_PATTERN.match?(sql)

      @mutex.synchronize do
        @events << [payload[:connection], sql]
      end
    end
  end

  def count_for(connection)
    @mutex.synchronize do
      @events.count { |event_connection, _sql| event_connection.equal?(connection) }
    end
  end

  def sqls_for(connection)
    @mutex.synchronize do
      @events.select { |event_connection, _sql| event_connection.equal?(connection) }.map(&:last)
    end
  end

  def close
    ActiveSupport::Notifications.unsubscribe(@subscriber)
  end
end

class SynchronizedThreadCut
  def initialize
    @ready = Queue.new
    @proceed = Queue.new
    @cross = nil
  end

  def call(_world)
    @ready.push(true)
    @proceed.pop
    @cross
  end

  def wait_ready(timeout: 10)
    @ready.pop(timeout:)
  end

  def deliver(cross)
    @cross = cross
    @proceed.push(true)
  end
end

class FiberCut
  def call(_world)
    Fiber.yield(:at_cut)
  end
end

class ThreadBarrier
  def initialize(count)
    @count = count
    @arrived = 0
    @generation = 0
    @mutex = Mutex.new
    @condition = ConditionVariable.new
  end

  def wait
    @mutex.synchronize do
      @arrived += 1
      generation = @generation
      if @arrived == @count
        @arrived = 0
        @generation += 1
        @condition.broadcast
      else
        @condition.wait(@mutex) while @generation == generation
      end
    end
  end
end

class ScopeWorld
  DDL_STATEMENTS_PER_REMOVE = 4
  MAIN_COLUMNS = %w[name legacy note state].freeze

  Actor = Struct.new(:label, :migration, :checker, :connection, :pool)

  attr_reader :tmpdir, :primary_path, :archive_path, :primary_pool, :archive_pool, :actors, :counter

  def initialize(columns: MAIN_COLUMNS)
    @columns = columns
    @tmpdir = Dir.mktmpdir("strong-migrations-scope-")
    @primary_path = File.join(@tmpdir, "primary.sqlite3")
    @archive_path = File.join(@tmpdir, "archive.sqlite3")

    primary_config = database_config("primary", @primary_path)
    archive_config = database_config("archive", @archive_path)

    @primary_handler = ActiveRecord::ConnectionAdapters::ConnectionHandler.new
    @archive_handler = ActiveRecord::ConnectionAdapters::ConnectionHandler.new
    @primary_pool = @primary_handler.establish_connection(primary_config)
    @archive_pool = @archive_handler.establish_connection(archive_config)

    create_widgets(@primary_pool)
    create_widgets(@archive_pool)

    @counter = DdlCounter.new
    @actors = {
      a: build_actor(:a, 9101, @primary_pool.checkout),
      b: build_actor(:b, 9102, @primary_pool.checkout),
      c: build_actor(:c, 9103, @archive_pool.checkout)
    }
  end

  def a
    actors[:a]
  end

  def b
    actors[:b]
  end

  def c
    actors[:c]
  end

  def close
    @counter&.close
    actors&.each_value { |actor| actor.pool.checkin(actor.connection) rescue nil }
    @primary_pool&.disconnect! rescue nil
    @archive_pool&.disconnect! rescue nil
    FileUtils.remove_entry(@tmpdir) rescue nil
  end

  private

  def database_config(name, path)
    ActiveRecord::DatabaseConfigurations::HashConfig.new(
      "test",
      name,
      adapter: "sqlite3",
      database: path
    )
  end

  def create_widgets(pool)
    pool.with_connection do |connection|
      connection.create_table(:widgets) do |table|
        @columns.each { |column| table.string(column) }
      end
    end
  end

  def build_actor(label, version, connection)
    migration = ScopeMigration.new("Scope#{label.upcase}Migration", version)
    migration.instance_variable_set(:@connection, connection)
    checker = migration.send(:strong_migrations_checker)
    Actor.new(label, migration, checker, connection, connection.pool)
  end
end

class SafetyAssuredScopeTest < Minitest::Test
  def setup
    @previous_migration_verbose = ActiveRecord::Migration.verbose
    ActiveRecord::Migration.verbose = false

    @previous_checker_safe = StrongMigrations::Checker.safe
    StrongMigrations::Checker.safe = nil

    @previous_env = ENV["SAFETY_ASSURED"]
    ENV.delete("SAFETY_ASSURED")

    @previous_skipped_databases = StrongMigrations.skipped_databases.dup
    StrongMigrations.skipped_databases.clear
  end

  def teardown
    ActiveRecord::Migration.verbose = @previous_migration_verbose

    StrongMigrations::Checker.safe = @previous_checker_safe

    if @previous_env.nil?
      ENV.delete("SAFETY_ASSURED")
    else
      ENV["SAFETY_ASSURED"] = @previous_env
    end

    StrongMigrations.skipped_databases.clear
    StrongMigrations.skipped_databases.concat(@previous_skipped_databases || [])
    CrossConnectionChild.target_connection = nil
  end

  def test_three_real_checkers_share_primary_pool_but_have_independent_checkers
    world = ScopeWorld.new
    begin
      assert_same world.primary_pool, world.a.pool
      assert_same world.a.pool, world.b.pool
      assert_same world.a.connection.pool, world.b.connection.pool
      refute_same world.primary_pool, world.archive_pool
      refute_same world.a.pool, world.c.pool

      assert_equal "primary", world.a.checker.send(:db_config_name)
      assert_equal "primary", world.b.checker.send(:db_config_name)
      assert_equal "archive", world.c.checker.send(:db_config_name)
      assert_equal File.expand_path(world.primary_path), File.expand_path(world.a.pool.db_config.database)
      assert_equal File.expand_path(world.primary_path), File.expand_path(world.b.pool.db_config.database)
      assert_equal File.expand_path(world.archive_path), File.expand_path(world.c.pool.db_config.database)

      assert_same world.a.checker, world.a.migration.send(:strong_migrations_checker)
      assert_same world.b.checker, world.b.migration.send(:strong_migrations_checker)
      assert_same world.c.checker, world.c.migration.send(:strong_migrations_checker)
    ensure
      world.close
    end
  end

  def test_sequential_cut_isolates_a_scope_through_b_c_and_nested_failure
    world = ScopeWorld.new
    begin
      cut = ->(current_world) do
        {
          b: remove_column_result(current_world.b, :note),
          c: remove_column_result(current_world.c, :note)
        }
      end
      report = run_main_scenario(world, cut)
      assert_main_scenario_invariants(report, world)
      assert_equal Thread.current.object_id, report[:cut][:b][:thread_id]
      assert_equal Fiber.current.object_id, report[:cut][:b][:fiber_id]
      assert_equal Thread.current.object_id, report[:cut][:c][:thread_id]
      assert_equal Fiber.current.object_id, report[:cut][:c][:fiber_id]
    ensure
      world.close
    end
  end

  def test_fiber_interleaving_uses_explicit_synchronization_without_sharing_scope
    world = ScopeWorld.new
    begin
      fiber = Fiber.new { run_main_scenario(world, FiberCut.new) }

      assert_equal :at_cut, fiber.resume
      cross = {
        b: remove_column_result(world.b, :note),
        c: remove_column_result(world.c, :note)
      }
      report = fiber.resume(cross)

      assert_equal false, fiber.alive?
      assert_main_scenario_invariants(report, world)
    ensure
      world.close
    end
  end

  def test_threaded_cut_uses_queue_synchronization_and_repeats_interleaving
    2.times do
      world = ScopeWorld.new
      begin
        cut = SynchronizedThreadCut.new
        report = nil
        thread_error = nil
        thread = Thread.new do
          begin
            report = run_main_scenario(world, cut)
          rescue StandardError => error
            thread_error = error
          end
        end

        assert_equal true, cut.wait_ready
        cross = {
          b: remove_column_result(world.b, :note),
          c: remove_column_result(world.c, :note)
        }
        cut.deliver(cross)
        thread.join(30)

        assert_nil thread_error, thread_error&.full_message
        assert_equal false, thread.alive?
        assert_main_scenario_invariants(report, world)
      ensure
        world.close
      end
    end
  end

  def test_concurrent_threads_each_keep_their_own_scope_state
    barrier = ThreadBarrier.new(3)
    threads = 3.times.map do |index|
      Thread.new(index) do
        world = ScopeWorld.new
        barrier.wait
        cut = ->(current_world) do
          {
            b: remove_column_result(current_world.b, :note),
            c: remove_column_result(current_world.c, :note)
          }
        end
        report = run_main_scenario(world, cut)
        [world, report, nil]
      rescue StandardError => error
        [nil, nil, error]
      end
    end

    threads.each do |thread|
      world, report, error = thread.value
      assert_nil error, error&.full_message
      assert_main_scenario_invariants(report, world)
      world.close
    end
  end

  def test_nested_instance_blocks_restore_depth_after_inner_exception
    world = ScopeWorld.new
    begin
      a = world.a
      refute a.checker.safety_assured?

      assert_raises(SafetyScopeTestError) do
        a.migration.safety_assured do
          assert a.checker.safety_assured?
          a.migration.safety_assured do
            assert a.checker.safety_assured?
            raise SafetyScopeTestError, "deep nested failure"
          end
        end
      end

      refute a.checker.safety_assured?
    ensure
      world.close
    end
  end

  def test_explicit_global_checker_safe_still_exempts_all_checkers
    world = ScopeWorld.new
    begin
      StrongMigrations::Checker.safe = true
      begin
        b_result = remove_column_result(world.b, :note)
        c_result = remove_column_result(world.c, :note)
        assert_equal :executed, b_result[:outcome]
        assert_equal :executed, c_result[:outcome]
        assert_equal ScopeWorld::DDL_STATEMENTS_PER_REMOVE, world.counter.count_for(world.b.connection)
        assert_equal ScopeWorld::DDL_STATEMENTS_PER_REMOVE, world.counter.count_for(world.c.connection)
      ensure
        StrongMigrations::Checker.safe = nil
      end

      rejected = remove_column_result(world.b, :state)
      assert_equal :rejected, rejected[:outcome]
      assert_instance_of StrongMigrations::UnsafeMigration, rejected[:error]
      assert_equal ScopeWorld::DDL_STATEMENTS_PER_REMOVE, world.counter.count_for(world.b.connection)
    ensure
      world.close
    end
  end

  def test_class_level_safety_assured_keeps_block_convention_and_fiber_isolation
    StrongMigrations::Checker.safe = nil
    seen = []

    a_fiber = Fiber.new do
      StrongMigrations::Checker.safety_assured do
        seen << [:a_inside, !!StrongMigrations::Checker.safe]
        Fiber.yield
        raise SafetyScopeTestError, "class-level fiber failure"
      end
    rescue SafetyScopeTestError
      nil
    end

    a_fiber.resume
    b_fiber = Fiber.new { seen << [:b_inside, !!StrongMigrations::Checker.safe] }
    b_fiber.resume
    a_fiber.resume
    seen << [:a_after, !!StrongMigrations::Checker.safe]

    assert_equal [[:a_inside, true], [:b_inside, false], [:a_after, false]], seen
    assert_nil StrongMigrations::Checker.safe
  end

  def test_env_safety_assured_remains_global_override
    world = ScopeWorld.new
    begin
      ENV["SAFETY_ASSURED"] = "1"
      result = remove_column_result(world.c, :state)
      assert_equal :executed, result[:outcome]
      assert_equal ScopeWorld::DDL_STATEMENTS_PER_REMOVE, world.counter.count_for(world.c.connection)
    ensure
      ENV.delete("SAFETY_ASSURED")
      world.close
    end
  end

  def test_explicit_run_propagates_scope_to_cross_connection_nested_migration
    world = ScopeWorld.new(columns: %w[name cross])
    begin
      CrossConnectionChild.target_connection = world.c.connection

      world.a.migration.safety_assured do
        world.a.migration.run(CrossConnectionChild)
      end

      assert_equal ScopeWorld::DDL_STATEMENTS_PER_REMOVE, world.counter.count_for(world.c.connection)
      refute_includes world.c.connection.columns(:widgets).map(&:name), "cross"
      assert_includes world.c.connection.columns(:widgets).map(&:name), "name"
      assert_nil StrongMigrations::Checker.propagated_scope

      independent_c = remove_column_result(world.c, :name)
      assert_equal :rejected, independent_c[:outcome]
      assert_instance_of StrongMigrations::UnsafeMigration, independent_c[:error]
      assert_equal ScopeWorld::DDL_STATEMENTS_PER_REMOVE, world.counter.count_for(world.c.connection)
      refute world.c.checker.safety_assured?
    ensure
      CrossConnectionChild.target_connection = nil
      world.close
    end
  end

  private

  def remove_column_result(actor, column)
    context = {
      thread_id: Thread.current.object_id,
      fiber_id: Fiber.current.object_id
    }
    actor.migration.remove_column(:widgets, column)
    { outcome: :executed, error: nil, **context }
  rescue StrongMigrations::UnsafeMigration => error
    { outcome: :rejected, error: error, **context }
  rescue StandardError => error
    { outcome: :other_error, error: error, **context }
  end

  def run_main_scenario(world, cut)
    report = {}
    report[:baseline] = {
      a: remove_column_result(world.a, :state),
      b: remove_column_result(world.b, :state),
      c: remove_column_result(world.c, :state)
    }

    inner_error = nil
    a_outer_state = nil
    a_after_inner_state = nil

    world.a.migration.safety_assured do
      a_outer_state = world.a.checker.safety_assured?
      report[:a_first] = remove_column_result(world.a, :legacy)

      report[:cut] = cut.call(world)

      begin
        world.a.migration.safety_assured do
          report[:a_inner] = remove_column_result(world.a, :note)
          raise SafetyScopeTestError, "nested safety_assured block raised on purpose"
        end
      rescue SafetyScopeTestError => error
        inner_error = error
      end

      a_after_inner_state = world.a.checker.safety_assured?
      report[:a_after_inner] = remove_column_result(world.a, :state)
    end

    report[:inner_error] = inner_error
    report[:a_outer_state] = a_outer_state
    report[:a_after_inner_state] = a_after_inner_state
    report[:a_after_outer] = remove_column_result(world.a, :name)
    report[:ddl] = {
      a: world.counter.count_for(world.a.connection),
      b: world.counter.count_for(world.b.connection),
      c: world.counter.count_for(world.c.connection)
    }
    report[:a_sqls] = world.counter.sqls_for(world.a.connection)
    report
  end

  def assert_main_scenario_invariants(report, world)
    report[:baseline].each_value do |result|
      assert_equal :rejected, result[:outcome]
      assert_instance_of StrongMigrations::UnsafeMigration, result[:error]
    end

    assert_equal true, report[:a_outer_state]
    assert_equal :executed, report[:a_first][:outcome]

    assert_equal :rejected, report[:cut][:b][:outcome]
    assert_instance_of StrongMigrations::UnsafeMigration, report[:cut][:b][:error]
    assert_checker_backtrace(report[:cut][:b][:error])

    assert_equal :rejected, report[:cut][:c][:outcome]
    assert_instance_of StrongMigrations::UnsafeMigration, report[:cut][:c][:error]
    assert_checker_backtrace(report[:cut][:c][:error])

    assert_instance_of SafetyScopeTestError, report[:inner_error]
    assert_match(/nested safety_assured block raised/, report[:inner_error].message)
    assert_includes report[:inner_error].backtrace.join("\n"), "safety_assured_scope_test.rb"

    assert_equal true, report[:a_after_inner_state]
    assert_equal :executed, report[:a_inner][:outcome]
    assert_equal :executed, report[:a_after_inner][:outcome]

    assert_equal :rejected, report[:a_after_outer][:outcome]
    assert_instance_of StrongMigrations::UnsafeMigration, report[:a_after_outer][:error]
    assert_checker_backtrace(report[:a_after_outer][:error])

    assert_equal 3 * ScopeWorld::DDL_STATEMENTS_PER_REMOVE, report[:ddl][:a],
                 "expected three SQLite table rebuilds:\n#{report[:a_sqls].join("\n")}"
    assert_equal 0, report[:ddl][:b], "B must not execute DDL through A's temporary scope"
    assert_equal 0, report[:ddl][:c], "C must not execute DDL through A's temporary scope"

    assert_equal %w[id name], world.a.connection.columns(:widgets).map(&:name)
    assert_equal %w[id name], world.b.connection.columns(:widgets).map(&:name)
    assert_equal %w[id name legacy note state], world.c.connection.columns(:widgets).map(&:name)
  end

  def assert_checker_backtrace(error)
    backtrace = error.backtrace.join("\n")
    assert_includes backtrace, "strong_migrations/checker.rb"
    assert_includes backtrace, "Checker#perform"
    assert_includes backtrace, "safety_assured_scope_test.rb"
  end
end
