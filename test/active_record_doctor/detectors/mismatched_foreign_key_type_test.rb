# frozen_string_literal: true

class ActiveRecordDoctor::Detectors::MismatchedForeignKeyTypeTest < Minitest::Test
  def test_mismatched_foreign_key_type_is_reported
    require_foreign_keys_of_different_type!

    Context.create_table(:companies, id: :smallint)
    Context.create_table(:users) do |t|
      t.references :company, foreign_key: true, type: :integer
    end

    if sqlite?
      assert_problems(<<~OUTPUT)
        users.company_id is a foreign key of type INTEGER and references companies.id of type smallint - foreign keys should be of the same type as the referenced column
      OUTPUT
    else
      assert_problems(<<~OUTPUT)
        users.company_id is a foreign key of type integer and references companies.id of type smallint - foreign keys should be of the same type as the referenced column
      OUTPUT
    end
  end

  def test_matched_foreign_key_type_is_not_reported
    Context.create_table(:companies)
    Context.create_table(:users) do |t|
      t.references :company, foreign_key: true
    end

    refute_problems
  end

  def test_mismatched_foreign_key_with_non_primary_key_type_is_reported
    require_foreign_keys_of_different_type!

    Context.create_table(:companies, id: :bigint) do |t|
      t.string :code
      t.index :code, unique: true
    end
    Context.create_table(:users) do |t|
      t.text :code
      t.foreign_key :companies, table: :companies, column: :code, primary_key: :code
    end

    if sqlite?
      assert_problems(<<~OUTPUT)
        users.code is a foreign key of type TEXT and references companies.code of type varchar - foreign keys should be of the same type as the referenced column
      OUTPUT
    else
      assert_problems(<<~OUTPUT)
        users.code is a foreign key of type text and references companies.code of type character varying - foreign keys should be of the same type as the referenced column
      OUTPUT
    end
  end

  def test_matched_foreign_key_with_non_primary_key_type_is_not_reported
    # MySQL does not allow foreign keys to have different type than paired primary keys
    return if mysql?

    Context.create_table(:companies, id: :bigint) do |t|
      t.string :code
      t.index :code, unique: true
    end
    Context.create_table(:users) do |t|
      t.string :code
      t.foreign_key :companies, table: :companies, column: :code, primary_key: :code
    end

    refute_problems
  end

  def test_config_ignore_tables
    require_foreign_keys_of_different_type!

    Context.create_table(:companies, id: :bigint)
    Context.create_table(:users) do |t|
      t.references :company, foreign_key: true, type: :integer
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :mismatched_foreign_key_type,
          ignore_tables: ["users"]
      end
    CONFIG

    refute_problems
  end

  def test_global_ignore_tables
    require_foreign_keys_of_different_type!

    Context.create_table(:companies, id: :bigint)
    Context.create_table(:users) do |t|
      t.references :company, foreign_key: true, type: :integer
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.global :ignore_tables, ["users"]
      end
    CONFIG

    refute_problems
  end

  def test_config_ignore_columns
    require_foreign_keys_of_different_type!

    Context.create_table(:companies, id: :bigint)
    Context.create_table(:users) do |t|
      t.references :company, foreign_key: true, type: :integer
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :mismatched_foreign_key_type,
          ignore_columns: ["users.company_id"]
      end
    CONFIG

    refute_problems
  end

  def test_composite_foreign_key_pairs_follow_constraint_order
    require_foreign_keys_of_different_type!

    # The constraint order is (tenant_z, user_a) -> (tenant_id, id).
    # Alphabetical ordering would cross the pairs because "id" sorts before
    # "tenant_id" while "tenant_z" sorts before "user_a", pairing the narrow
    # source column with the integer target and vice versa. Only the pair in
    # the actual constraint order (user_a smallint -> id bigint) is incompatible.
    Context.create_table(:users, id: false) do |t|
      t.bigint :id
      t.integer :tenant_id
      t.index [:tenant_id, :id], unique: true, name: "index_users_on_tenant_id_and_id"
    end
    Context.create_table(:members) do |t|
      t.integer :tenant_z
      t.column :user_a, :smallint
      t.foreign_key :users,
        column: [:tenant_z, :user_a],
        primary_key: [:tenant_id, :id],
        name: "members_tenant_composite_fk"
    end

    assert_problems(<<~OUTPUT)
      members.user_a is a foreign key of type smallint and references users.id of type bigint - foreign keys should be of the same type as the referenced column
    OUTPUT
  end

  def test_matched_composite_foreign_key_is_not_reported
    Context.create_table(:users, id: false) do |t|
      t.bigint :id
      t.integer :tenant_id
      t.index [:tenant_id, :id], unique: true, name: "index_users_on_tenant_id_and_id"
    end
    Context.create_table(:members) do |t|
      t.integer :tenant_z
      t.bigint :user_id
      t.foreign_key :users,
        column: [:tenant_z, :user_id],
        primary_key: [:tenant_id, :id],
        name: "members_tenant_composite_fk"
    end

    refute_problems
  end

  def test_composite_foreign_key_reports_each_mismatched_pair
    require_foreign_keys_of_different_type!

    Context.create_table(:users, id: false) do |t|
      t.bigint :id
      t.integer :tenant_id
      t.index [:tenant_id, :id], unique: true, name: "index_users_on_tenant_id_and_id"
    end
    Context.create_table(:members) do |t|
      t.bigint :tenant_z
      t.column :user_a, :smallint
      t.foreign_key :users,
        column: [:tenant_z, :user_a],
        primary_key: [:tenant_id, :id],
        name: "members_tenant_composite_fk"
    end

    if sqlite?
      assert_problems(<<~OUTPUT)
        members.tenant_z is a foreign key of type bigint and references users.tenant_id of type INTEGER - foreign keys should be of the same type as the referenced column
        members.user_a is a foreign key of type smallint and references users.id of type bigint - foreign keys should be of the same type as the referenced column
      OUTPUT
    else
      assert_problems(<<~OUTPUT)
        members.tenant_z is a foreign key of type bigint and references users.tenant_id of type integer - foreign keys should be of the same type as the referenced column
        members.user_a is a foreign key of type smallint and references users.id of type bigint - foreign keys should be of the same type as the referenced column
      OUTPUT
    end
  end

  def test_config_ignore_columns_applies_to_each_composite_pair
    require_foreign_keys_of_different_type!

    Context.create_table(:users, id: false) do |t|
      t.bigint :id
      t.integer :tenant_id
      t.index [:tenant_id, :id], unique: true, name: "index_users_on_tenant_id_and_id"
    end
    Context.create_table(:members) do |t|
      t.integer :tenant_z
      t.column :user_a, :smallint
      t.foreign_key :users,
        column: [:tenant_z, :user_a],
        primary_key: [:tenant_id, :id],
        name: "members_tenant_composite_fk"
    end

    config_file(<<-CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :mismatched_foreign_key_type,
          ignore_columns: ["members.user_a"]
      end
    CONFIG

    refute_problems
  end
end
