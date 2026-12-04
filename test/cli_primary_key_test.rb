require_relative "test_helper_no_db"

class CliPrimaryKeyTest < Minitest::Test
  def test_fill_aborts_when_primary_key_is_undeterminable
    cli = build_cli
    table = PgSlice::Table.new("public", "Posts")
    info = PgSlice::Table::PrimaryKeyInfo.new("public.posts_pkey", "CREATE UNIQUE INDEX", [], ["tenant", "id", "payload"], false)

    table.stubs(:primary_key_info).returns(info)
    table.expects(:primary_key).never

    error = assert_raises(Thor::Error) do
      cli.send(:fill_primary_key, table)
    end
    assert_includes error.message, "cannot be determined"
  end

  def test_fill_uses_first_real_key_column
    cli = build_cli
    table = PgSlice::Table.new("public", "Posts")
    info = PgSlice::Table::PrimaryKeyInfo.new("public.posts_pkey", "CREATE UNIQUE INDEX", ["tenant", "id"], ["payload"], true)

    table.stubs(:primary_key_info).returns(info)
    assert_equal "tenant", cli.send(:fill_primary_key, table)
  end

  def test_partition_primary_key_returns_only_key_columns
    cli = build_cli
    table = PgSlice::Table.new("public", "Posts")
    info = PgSlice::Table::PrimaryKeyInfo.new("public.posts_pkey", "CREATE UNIQUE INDEX", ["tenant", "id"], ["payload"], true)

    table.stubs(:primary_key_info).returns(info)
    assert_equal ["tenant", "id"], cli.send(:partition_primary_key, table)
  end

  def test_partition_primary_key_aborts_when_undeterminable
    cli = build_cli
    table = PgSlice::Table.new("public", "Posts")
    info = PgSlice::Table::PrimaryKeyInfo.new("public.posts_pkey", "CREATE UNIQUE INDEX", [], ["tenant", "id", "payload"], false)

    table.stubs(:primary_key_info).returns(info)
    error = assert_raises(Thor::Error) do
      cli.send(:partition_primary_key, table)
    end
    assert_includes error.message, "cannot be determined"
  end

  def test_partition_primary_key_discovery_happens_once
    cli = build_cli
    table = PgSlice::Table.new("public", "Posts")
    info = PgSlice::Table::PrimaryKeyInfo.new("public.posts_pkey", "CREATE UNIQUE INDEX", ["id"], ["payload"], true)

    table.expects(:primary_key_info).once.returns(info)
    assert_equal ["id"], cli.send(:partition_primary_key, table)
  end

  private

  def build_cli
    cli = PgSlice::CLI.allocate
    logged = []
    cli.define_singleton_method(:log_sql) { |message = nil| logged << message if message }
    cli.define_singleton_method(:abort) { |message| raise Thor::Error, message }
    cli
  end
end
