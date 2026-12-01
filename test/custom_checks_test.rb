require_relative "test_helper"

class CustomCheckAddColumn < TestMigration
  def change
    add_column :users, :custom_check_probe, :string
  end
end

class CustomCheckOrder < TestMigration
  def change
    add_column :users, :custom_check_order, :string
  end
end

class CustomExecute < TestMigration
  def up
    execute "SELECT 1"
  end
end

class CustomChecksTest < Minitest::Test
  def test_scope_by_database_and_version_preserves_registration_order
    events = []

    with_checks do
      StrongMigrations.add_check(:analytics_rule, database: :analytics, start_after: 100) do |method, _args|
        events << [:analytics, method]
      end
      StrongMigrations.add_check do |method, _args|
        events << [:legacy, method]
      end

      with_database(:primary) { migrate_probe(200) }
      with_database(:analytics) { migrate_probe(90) }
      with_database(:analytics) { migrate_probe(200) }
      with_database(:analytics_other) { migrate_probe(200) }
    end

    assert_equal [
      [:legacy, :add_column],
      [:legacy, :add_column],
      [:analytics, :add_column],
      [:legacy, :add_column],
      [:legacy, :add_column]
    ], events
  end

  def test_same_name_custom_rule_is_independent_from_builtin_check
    events = []
    previous_checks = StrongMigrations.enabled_checks
    StrongMigrations.enabled_checks = previous_checks.dup

    with_checks do
      StrongMigrations.add_check(:execute) do |method, _args|
        events << method
        stop! "custom execute stopped"
      end

      builtin_error = assert_raises(StrongMigrations::UnsafeMigration) { migrate CustomExecute }
      assert_equal :execute, builtin_error.check_name
      assert_equal "built-in", builtin_error.check_type
      assert_match "rule: built-in:execute", builtin_error.message
      assert_empty events

      StrongMigrations.disable_check(:execute)
      custom_error = assert_raises(StrongMigrations::UnsafeMigration) { migrate CustomExecute }
      assert_equal :execute, custom_error.check_name
      assert_equal "custom", custom_error.check_type
      assert_match "rule: custom:execute", custom_error.message
      assert_equal [:execute], events
    end
  ensure
    StrongMigrations.enabled_checks = previous_checks
  end

  def test_error_includes_real_rule_and_migration_source
    with_checks do
      StrongMigrations.add_check(:source_rule, database: :analytics, start_after: 100) do
        raise ArgumentError, "custom failure"
      end

      with_database(:analytics) do
        error = assert_raises(ArgumentError) { migrate_probe(200) }
        assert_match "custom failure", error.message
        assert_match "rule: custom:source_rule", error.message
        assert_match "migration: CustomCheckAddColumn (v200)", error.message
        assert_equal :source_rule, error.check_name
        assert_equal 200, error.migration_version
      end
    end
  end

  def test_removing_a_scoped_check_allows_the_migration_to_run
    with_checks do
      check = StrongMigrations.add_check(:removable_rule, database: :analytics, start_after: 100) do
        stop! "remove me"
      end

      with_database(:analytics) do
        assert_raises(StrongMigrations::UnsafeMigration) { migrate_probe(200) }
        StrongMigrations.remove_check(check)
        assert_safe CustomCheckAddColumn, version: 200
      end
    end
  ensure
    connection.remove_column(:users, :custom_check_probe) if connection.column_exists?(:users, :custom_check_probe)
  end

  def test_unnamed_rule_warning_is_attributed
    with_checks do
      StrongMigrations.add_check do
        warn "legacy warning"
      end

      with_database(:analytics) do
        assert_output(nil, /legacy warning .*rule: custom:unnamed.*CustomCheckAddColumn \(v200\)/) do
          migrate_probe(200)
        end
      end
    end
  end

  def test_unnamed_rule_error_is_attributed
    with_checks do
      StrongMigrations.add_check do
        stop! "legacy stop"
      end

      with_database(:analytics) do
        error = assert_raises(StrongMigrations::UnsafeMigration) { migrate_probe(200) }
        assert_match "rule: custom:unnamed", error.message
        assert_match "migration: CustomCheckAddColumn (v200)", error.message
      end
    end
  end

  def test_rules_run_before_ddl_in_registration_order
    events = []

    with_checks do
      StrongMigrations.add_check(:first_rule) { |_method, _args| events << :first_rule }
      StrongMigrations.add_check(:second_rule) { |_method, _args| events << :second_rule }

      callback = lambda do |_, _, _, _, payload|
        events << :ddl if payload[:sql].include?("custom_check_order")
      end

      ActiveSupport::Notifications.subscribed(callback, "sql.active_record") do
        migrate CustomCheckOrder
      end
    end

    assert_equal [:first_rule, :second_rule, :ddl], events
  ensure
    connection.remove_column(:users, :custom_check_order) if connection.column_exists?(:users, :custom_check_order)
  end

  private

  def connection
    ActiveRecord::Base.connection
  end

  def with_checks
    previous_checks = StrongMigrations.checks
    StrongMigrations.checks = []
    yield
  ensure
    StrongMigrations.checks = previous_checks
  end

  def migrate_probe(version)
    migrate CustomCheckAddColumn, version: version
  ensure
    connection.remove_column(:users, :custom_check_probe) if connection.column_exists?(:users, :custom_check_probe)
  end

  def with_database(database)
    previous_configurations = ActiveRecord::Base.configurations
    previous_db_config = ActiveRecord::Base.connection_db_config.configuration_hash

    ActiveRecord::Base.configurations = {
      "test" => {
        "primary" => previous_db_config,
        "analytics" => previous_db_config,
        "analytics_other" => previous_db_config
      }
    }
    ActiveRecord::Base.establish_connection(database)
    yield
  ensure
    ActiveRecord::Base.configurations = previous_configurations if previous_configurations
    ActiveRecord::Base.establish_connection(previous_db_config) if previous_db_config
  end
end
