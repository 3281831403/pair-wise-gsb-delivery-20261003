require_relative "test_helper_no_db"

class TableTest < Minitest::Test
  def setup
    @table = PgSlice::Table.new("public", "Posts")
  end

  def test_separates_included_columns_from_key_columns
    stub_catalog composite_rows(indnkeyatts: 2)

    info = @table.primary_key_info

    assert_equal ["tenant", "id"], info.columns
    assert_equal ["payload"], info.included_columns
    assert info.determinable?
    assert_equal ["tenant", "id"], @table.primary_key
    assert_equal "public.posts_pkey", info.index_name
    assert_includes info.indexdef, "INCLUDE"
  end

  def test_primary_key_keeps_indkey_order
    rows = [
      catalog_row("tenant", 1, "1 2 3", 2),
      catalog_row("payload", 3, "1 2 3", 2),
      catalog_row("id", 2, "1 2 3", 2)
    ]
    stub_catalog rows

    assert_equal ["tenant", "id"], @table.primary_key
    assert_equal ["payload"], @table.primary_key_info.included_columns
  end

  def test_simple_primary_key_with_payload
    rows = [
      catalog_row("id", 1, "1 2", 1),
      catalog_row("payload", 2, "1 2", 1)
    ]
    stub_catalog rows

    info = @table.primary_key_info

    assert_equal ["id"], info.columns
    assert_equal ["payload"], info.included_columns
    assert info.determinable?
    assert_equal "id", @table.primary_key[0]
  end

  def test_legacy_catalog_without_indnkeyatts_treats_all_positions_as_keys
    rows = composite_rows(indnkeyatts: nil)
    stub_catalog rows

    info = @table.primary_key_info

    assert_equal ["tenant", "id", "payload"], info.columns
    assert_equal [], info.included_columns
    assert info.determinable?
    assert_equal ["tenant", "id", "payload"], @table.primary_key
  end

  def test_legacy_simple_primary_key_without_included_columns
    rows = [catalog_row("id", 1, "1", nil)]
    stub_catalog rows

    info = @table.primary_key_info

    assert_equal ["id"], info.columns
    assert_equal [], info.included_columns
    assert info.determinable?
  end

  def test_undeterminable_when_key_count_is_out_of_range
    rows = composite_rows(indnkeyatts: 9)
    stub_catalog rows

    info = @table.primary_key_info

    refute info.determinable?
    assert_equal [], info.columns
    assert_equal ["tenant", "id", "payload"], info.included_columns
    assert_equal [], @table.primary_key
  end

  def test_undeterminable_when_catalog_rows_disagree
    rows = [
      catalog_row("tenant", 1, "1 2 3", 2),
      catalog_row("id", 2, "1 2 3", 3),
      catalog_row("payload", 3, "1 2 3", 2)
    ]
    stub_catalog rows

    info = @table.primary_key_info

    refute info.determinable?
    assert_equal [], info.columns
  end

  def test_no_primary_key
    stub_catalog []

    info = @table.primary_key_info

    assert_equal [], info.columns
    assert_equal [], info.included_columns
    assert info.determinable?
    assert_nil info.index_name
    assert_equal [], @table.primary_key
  end

  def test_diagnostic_names_full_index_and_column_groups
    stub_catalog composite_rows(indnkeyatts: 2)

    message = @table.primary_key_diagnostic

    assert_includes message, "public.posts_pkey"
    assert_includes message, "INCLUDE (payload)"
    assert_includes message, "key columns (tenant, id)"
    assert_includes message, "included columns (payload)"
  end

  def test_diagnostic_flags_undeterminable_state
    stub_catalog composite_rows(indnkeyatts: 0)

    message = @table.primary_key_diagnostic

    assert_includes message, "cannot distinguish"
    assert_includes message, "payload"
    refute_includes message, "ADD PRIMARY KEY"
  end

  def test_discovery_runs_once_per_info_call
    rows = composite_rows(indnkeyatts: 2)
    stub_catalog(rows).once

    info = @table.primary_key_info
    assert_equal ["tenant", "id"], info.columns
    assert_equal ["payload"], info.included_columns
  end

  private

  def catalog_row(name, attnum, indkey, indnkeyatts = nil, indexdef = default_indexdef)
    row = {
      "attname" => name,
      "attnum" => attnum.to_s,
      "indkey" => indkey,
      "index_name" => "public.posts_pkey",
      "indexdef" => indexdef
    }
    row["indnkeyatts"] = indnkeyatts.to_s unless indnkeyatts.nil?
    row
  end

  def composite_rows(indnkeyatts: 2)
    [
      catalog_row("tenant", 1, "1 2 3", indnkeyatts),
      catalog_row("id", 2, "1 2 3", indnkeyatts),
      catalog_row("payload", 3, "1 2 3", indnkeyatts)
    ]
  end

  def default_indexdef
    "CREATE UNIQUE INDEX posts_pkey ON public.posts USING btree (tenant, id) INCLUDE (payload)"
  end

  def stub_catalog(rows)
    @table.stubs(:execute).returns(rows)
  end
end
