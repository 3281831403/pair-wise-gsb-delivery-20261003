# frozen_string_literal: true

class ActiveRecordDoctor::Detectors::ExtraneousIndexesTest < Minitest::Test
  def test_index_on_primary_key_is_duplicate
    Context.create_table(:users) do |t|
      t.index :id
    end

    assert_problems(<<OUTPUT)
remove index_users_on_id from users - coincides with the primary key on the table
OUTPUT
  end

  def test_partial_index_on_primary_key
    require_partial_indexes!

    Context.create_table(:users) do |t|
      t.boolean :admin
      t.index :id, where: "admin"
    end

    refute_problems
  end

  def test_index_on_non_standard_primary_key
    Context.create_table(:profiles, primary_key: :user_id) do |t|
      t.index :user_id
    end

    assert_problems(<<OUTPUT)
remove index_profiles_on_user_id from profiles - coincides with the primary key on the table
OUTPUT
  end

  def test_non_unique_version_of_index_is_duplicate
    Context.create_table(:users) do |t|
      t.string :email
      t.index :email, unique: true, name: "unique_index_on_users_email"
      t.index :email, name: "index_users_on_email"
    end

    assert_problems(<<OUTPUT)
remove the index index_users_on_email from the table users - queries should be able to use the following index instead: unique_index_on_users_email
OUTPUT
  end

  def test_single_column_covered_by_unique_and_non_unique_multi_column_is_duplicate
    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.string :email
      t.index [:last_name, :first_name, :email]
      t.index [:last_name, :first_name],
        unique: true,
        name: "unique_index_on_users_last_name_and_first_name"
      t.index :last_name
    end

    assert_problems(<<OUTPUT)
remove the index index_users_on_last_name from the table users - queries should be able to use the following indices instead: index_users_on_last_name_and_first_name_and_email or unique_index_on_users_last_name_and_first_name
OUTPUT
  end

  def test_multi_column_covered_by_unique_and_non_unique_multi_column_is_duplicate
    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.string :email
      t.index [:last_name, :first_name, :email]
      t.index [:last_name, :first_name],
        unique: true,
        name: "unique_index_on_users_last_name_and_first_name"
      t.index [:last_name, :first_name]
    end

    assert_problems(<<OUTPUT)
remove the index index_users_on_last_name_and_first_name from the table users - queries should be able to use the following indices instead: index_users_on_last_name_and_first_name_and_email or unique_index_on_users_last_name_and_first_name
OUTPUT
  end

  def test_unique_index_with_fewer_columns
    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.index :first_name, unique: true
      t.index [:last_name, :first_name], unique: true
    end

    assert_problems(<<OUTPUT)
remove the index index_users_on_last_name_and_first_name from the table users - queries should be able to use the following index instead: index_users_on_first_name
OUTPUT
  end

  def test_expression_index_not_covered_by_multicolumn_index
    require_expression_indexes!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :email
      t.index "(lower(email))"
      t.index [:first_name, :email]
    end

    refute_problems
  end

  def test_unique_expression_index_not_covered_by_unique_multicolumn_index
    require_expression_indexes!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :email
      t.index "(lower(email))", unique: true
      t.index [:first_name, :email], unique: true
    end

    refute_problems
  end

  def test_not_covered_by_different_index_type
    require_additional_index_types!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.index [:last_name, :first_name], using: :btree

      if mysql?
        t.index :last_name, type: :fulltext
      elsif postgresql?
        t.index :last_name, using: :hash
      end
    end

    refute_problems
  end

  def test_not_covered_by_partial_index
    require_partial_indexes!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.boolean :active
      t.index [:last_name, :first_name], where: "active"
      t.index :last_name
    end

    refute_problems
  end

  def test_not_covered_with_different_opclasses
    require_operator_classes!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.index [:last_name, :first_name], opclass: :varchar_pattern_ops
      t.index :last_name
    end

    refute_problems
  end

  def test_single_column_covered_by_multi_column_on_materialized_view_is_duplicate
    require_materialized_views!

    begin
      Context.create_table(:users) do |t|
        t.string :first_name
        t.string :last_name
        t.integer :age
      end

      connection = ActiveRecord::Base.connection
      connection.execute(<<-SQL)
        CREATE MATERIALIZED VIEW user_initials AS
          SELECT first_name, last_name FROM users
      SQL

      connection.add_index(:user_initials, [:last_name, :first_name])
      connection.add_index(:user_initials, :last_name)

      assert_problems(<<OUTPUT)
remove the index index_user_initials_on_last_name from the table user_initials - queries should be able to use the following index instead: index_user_initials_on_last_name_and_first_name
OUTPUT
    ensure
      connection.execute("DROP MATERIALIZED VIEW user_initials")
    end
  end

  def test_include_index_covered_by_other_non_include_index
    require_non_key_index_columns!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.index [:last_name, :first_name]
      t.index :last_name, include: :first_name
    end

    assert_problems(<<OUTPUT)
remove the index index_users_on_last_name from the table users - queries should be able to use the following index instead: index_users_on_last_name_and_first_name
OUTPUT
  end

  def test_include_index_covered_by_other_include_index
    require_non_key_index_columns!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.integer :age
      t.index :last_name, include: [:age, :first_name], name: "index1_users_on_last_name"
      t.index :last_name, include: :first_name, name: "index2_users_on_last_name"
    end

    assert_problems(<<OUTPUT)
remove the index index2_users_on_last_name from the table users - queries should be able to use the following index instead: index1_users_on_last_name
OUTPUT
  end

  def test_include_index_not_covered_by_other_index
    require_non_key_index_columns!

    Context.create_table(:users) do |t|
      t.string :first_name
      t.string :last_name
      t.integer :age
      t.index [:first_name, :last_name]
      t.index :last_name, include: :first_name
    end

    refute_problems
  end

  def test_config_ignore_tables
    # The detector recognizes two kinds of errors and both must take
    # ignore_tables into account. We trigger those errors by indexing the
    # primary key (the first extraneous index) and then indexing email twice
    # (index2... is the other extraneous index).
    Context.create_table(:users) do |t|
      t.index :id
      t.string :email

      t.index :email, name: "index1_on_users_email"
      t.index :email, name: "index2_on_users_email"
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :extraneous_indexes,
          ignore_tables: ["users"]
      end
    CONFIG

    refute_problems
  end

  def test_config_ignore_tables_regexp
    Context.create_table(:users_tmp) do |t|
      t.index :id
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :extraneous_indexes,
          ignore_tables: [/_tmp\\z/]
      end
    CONFIG

    refute_problems
  end

  def test_config_ignore_tables_string_ignores_exact_match
    Context.create_table(:users) do |t|
      t.index :id
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :extraneous_indexes,
          ignore_tables: ["users_profiles"]
      end
    CONFIG

    assert_problems(<<OUTPUT)
remove index_users_on_id from users - coincides with the primary key on the table
OUTPUT
  end

  def test_config_global_ignore_tables
    Context.create_table(:users) do |t|
      t.index :id
      t.string :email

      t.index :email, name: "index1_on_users_email"
      t.index :email, name: "index2_on_users_email"
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.global :ignore_tables, ["users"]
      end
    CONFIG

    refute_problems
  end

  def test_config_global_ignore_indexes
    Context.create_table(:users) do |t|
      t.index :id
      t.string :email

      t.index :email, name: "index1_on_users_email"
      t.index :email, name: "index2_on_users_email"
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.global :ignore_indexes, [
          "index1_on_users_email",
          "index2_on_users_email",
          "index_users_on_id",
        ]
      end
    CONFIG

    refute_problems
  end

  def test_config_detector_ignore_indexes
    Context.create_table(:users) do |t|
      t.index :id
      t.string :email
      t.string :api_key

      t.index :email, name: "index_on_users_email"
      t.index [:email, :api_key], name: "index_on_users_email_and_api_key"
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :extraneous_indexes,
          ignore_indexes: ["index_users_on_id", "index_on_users_email"]
      end
    CONFIG

    refute_problems
  end

  def test_config_detector_ignore_indexes_regexp
    Context.create_table(:users) do |t|
      t.index :id
      t.string :email
      t.string :api_key

      t.index :email, name: "index_users_on_email"
      t.index [:email, :api_key], name: "index_users_on_email_and_api_key"
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :extraneous_indexes,
          ignore_indexes: [/\\Aindex_users_/]
      end
    CONFIG

    refute_problems
  end

  def test_read_constraint_uses_backward_scan_for_matching_order
    index_a = synthetic_index("index_a", ["tenant", "updated_at"])
    index_b = synthetic_index(
      "index_b",
      ["tenant", "updated_at", "id"],
      orders: {"updated_at" => "DESC NULLS FIRST"}
    )
    index_c = synthetic_index(
      "index_c",
      ["tenant", "updated_at", "id"],
      orders: {"updated_at" => "DESC NULLS LAST"}
    )

    detector, problems = synthetic_problems(
      [
        {
          table: "events",
          equalities: ["tenant"],
          order: "updated_at ASC NULLS LAST"
        }
      ],
      [index_a, index_b, index_c]
    )

    assert_equal(1, problems.count)
    problem = problems.find { |candidate| candidate[:extraneous_index] == "index_a" }
    refute_nil(problem)
    assert_equal(["index_b"], problem[:replacement_indexes])

    reads = problem[:replacement_reads]["index_b"]
    assert_equal(:backward, reads.first.last)
    assert_equal("updated_at ASC NULLS LAST", reads.first.first.order.first.to_s)

    message = detector.send(:message, **problem)
    assert_includes(message, "index_b (backward scan preserving")
    assert_includes(message, "updated_at ASC NULLS LAST")
  end

  def test_read_constraint_does_not_use_backward_scan_when_tenant_is_not_fixed
    index_a = synthetic_index("index_a", ["tenant", "updated_at"])
    index_b = synthetic_index(
      "index_b",
      ["tenant", "updated_at", "id"],
      orders: {"updated_at" => "DESC NULLS FIRST"}
    )
    index_c = synthetic_index(
      "index_c",
      ["tenant", "updated_at", "id"],
      orders: {"updated_at" => "DESC NULLS LAST"}
    )

    _detector, problems = synthetic_problems(
      [
        {
          table: "events",
          order: "updated_at ASC NULLS LAST"
        }
      ],
      [index_a, index_b, index_c]
    )

    assert_empty(problems)
  end

  def test_without_read_constraints_single_column_index_is_still_covered
    index_a = synthetic_index("index_a", ["tenant"])
    index_b = synthetic_index("index_b", ["tenant", "updated_at"])

    _detector, problems = synthetic_problems([], [index_a, index_b])

    assert_equal(1, problems.count)
    assert_equal(["index_b"], problems.first[:replacement_indexes])
  end

  def test_read_constraint_keeps_single_column_prefix_covered
    index_a = synthetic_index("index_a", ["tenant"])
    index_b = synthetic_index("index_b", ["tenant", "updated_at"])

    _detector, problems = synthetic_problems(
      [
        {
          table: "events",
          equalities: ["tenant"],
          order: "updated_at ASC NULLS LAST"
        }
      ],
      [index_a, index_b]
    )

    problem = problems.find { |candidate| candidate[:extraneous_index] == "index_a" }
    refute_nil(problem)
    assert_equal(["index_b"], problem[:replacement_indexes])
  end

  private

  def synthetic_index(name, columns, orders: {})
    ActiveRecord::ConnectionAdapters::IndexDefinition.new(
      "events",
      name,
      false,
      columns,
      orders: orders
    )
  end

  def synthetic_problems(read_constraints, indexes)
    settings = {
      enabled: true,
      ignore_tables: [],
      ignore_indexes: [],
      read_constraints: read_constraints
    }
    config = ActiveRecordDoctor::Config.new({}, {extraneous_indexes: settings})
    detector = ActiveRecordDoctor::Detectors::ExtraneousIndexes.new(
      config: config,
      logger: ActiveRecordDoctor::Logger::Dummy.new,
      io: StringIO.new
    )

    detector.define_singleton_method(:each_data_source) do |**_options, &block|
      block.call("events")
    end
    detector.define_singleton_method(:each_index) do |_table, **_options, &block|
      indexes.each { |index| block.call(index, indexes) }
    end

    detector.send(:subindexes_of_multi_column_indexes)

    [detector, detector.instance_variable_get(:@problems)]
  end
end
