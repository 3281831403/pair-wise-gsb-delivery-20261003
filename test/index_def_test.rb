require_relative "test_helper_no_db"

class IndexDefTest < Minitest::Test
  def setup
    @cli = PgSlice::CLI.new
    @target = PgSlice::Table.new("public", "Posts 2026")
    @target_sql = '"public"."Posts 2026"'
  end

  def test_fast_path_named_index
    assert_rewrite(
      "CREATE INDEX idx_created_at ON public.\"Posts\" USING btree (\"createdAt\")",
      "CREATE INDEX ON #{@target_sql} USING btree (\"createdAt\");"
    )
  end

  def test_fast_path_unnamed_index
    assert_rewrite(
      "CREATE INDEX ON public.\"Posts\" USING btree (\"createdAt\")",
      "CREATE INDEX ON #{@target_sql} USING btree (\"createdAt\");"
    )
  end

  def test_fast_path_unique_index
    assert_rewrite(
      "CREATE UNIQUE INDEX posts_pkey ON public.\"Posts\" USING btree (\"Id\")",
      "CREATE UNIQUE INDEX ON #{@target_sql} USING btree (\"Id\");"
    )
  end

  def test_source_relation_with_spaces
    assert_rewrite(
      "CREATE INDEX idx_spaced ON public.\"Order Items\" USING btree (\"Id\")",
      "CREATE INDEX ON #{@target_sql} USING btree (\"Id\");"
    )
  end

  def test_unnamed_index_on_relation_with_spaces
    assert_rewrite(
      "CREATE INDEX ON public.\"Order Items\" USING btree (\"createdAt\")",
      "CREATE INDEX ON #{@target_sql} USING btree (\"createdAt\");"
    )
  end

  def test_quoted_schema_and_relation_with_spaces
    assert_rewrite(
      "CREATE INDEX idx_two ON \"my schema\".\"Order Items\" USING hash ((\"a\" + \"b\"))",
      "CREATE INDEX ON #{@target_sql} USING hash ((\"a\" + \"b\"));"
    )
  end

  def test_predicate_kept_byte_for_byte_when_it_contains_on_and_using
    predicate = "WHERE ((\"title\"::text = 'carry on using this'::text))"
    source = "CREATE INDEX idx_pred ON public.\"Order Items\" USING btree (\"Id\") #{predicate}"
    assert_rewrite(
      source,
      "CREATE INDEX ON #{@target_sql} USING btree (\"Id\") #{predicate};"
    )
  end

  def test_expression_include_options_and_predicate_are_preserved
    tail = "USING btree (\"a\") INCLUDE (\"b\") WITH (fillfactor=70) TABLESPACE pg_default WHERE (\"title\" = 'ON USING')"
    source = "CREATE INDEX idx_full ON public.\"Order Items\" #{tail}"
    assert_rewrite(
      source,
      "CREATE INDEX ON #{@target_sql} #{tail};"
    )
  end

  def test_expression_index_is_preserved
    assert_rewrite(
      "CREATE INDEX idx_expr ON public.\"Order Items\" USING btree ((lower((\"title\")::text)))",
      "CREATE INDEX ON #{@target_sql} USING btree ((lower((\"title\")::text)));"
    )
  end

  def test_unique_quoted_name_with_nulls_not_distinct
    assert_rewrite(
      "CREATE UNIQUE INDEX \"quoted name\" ON public.\"Order Items\" USING btree (\"Id\") NULLS NOT DISTINCT",
      "CREATE UNIQUE INDEX ON #{@target_sql} USING btree (\"Id\") NULLS NOT DISTINCT;"
    )
  end

  def test_relation_without_schema
    assert_rewrite(
      "CREATE INDEX idx_noschema ON \"Order Items\" USING btree (\"Id\")",
      "CREATE INDEX ON #{@target_sql} USING btree (\"Id\");"
    )
  end

  def test_target_relation_is_fully_qualified
    output = rewrite("CREATE INDEX idx ON public.\"Order Items\" USING btree (\"Id\")")
    refute_includes output, "Order Items"
    assert_includes output, @target_sql
  end

  def test_unparseable_definition_raises_naming_the_source
    error = assert_raises(Thor::Error) do
      rewrite("ALTER INDEX foo RENAME TO bar")
    end
    assert_includes error.message, "Could not rewrite index definition"
    assert_includes error.message, "public.Posts 2026"
    assert_includes error.message, "ALTER INDEX foo RENAME TO bar"
  end

  def test_definition_without_using_clause_raises
    assert_raises(Thor::Error) do
      rewrite("CREATE INDEX weird ON public.oops")
    end
  end

  private

  def rewrite(index_def)
    @cli.send(:make_index_def, index_def, @target)
  end

  def assert_rewrite(source, expected)
    assert_equal expected, rewrite(source)
  end
end
