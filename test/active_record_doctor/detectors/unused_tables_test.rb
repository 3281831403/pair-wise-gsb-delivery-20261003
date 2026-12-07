# frozen_string_literal: true

class ActiveRecordDoctor::Detectors::UnusedTablesTest < Minitest::Test
  ENABLED = <<~CONFIG
    ActiveRecordDoctor.configure do |config|
      config.detector :unused_tables, enabled: true
    end
  CONFIG

  def setup
    super
    @views = []
  end

  def teardown
    @views.each do |view|
      ActiveRecord::Base.connection.execute("DROP VIEW IF EXISTS #{view}")
    end
    super
  end

  def test_disabled_by_default
    Context.create_table(:users)

    refute_problems
  end

  def test_table_with_model
    config_file(ENABLED)

    # The transient model is the "model double": it proves which table the
    # application scope considers bound to a model.
    Context.create_table(:users) do
    end.define_model do
    end

    refute_problems
  end

  def test_table_without_model_or_view
    config_file(ENABLED)

    Context.create_table(:users)

    assert_problems(<<~OUTPUT)
      The users table is not referenced by any Rails model or view visible in the catalog and can be dropped
    OUTPUT
  end

  def test_table_reached_by_view_chain_without_model
    config_file(ENABLED)

    Context.create_table(:archive)
    create_view("middle", "CREATE VIEW middle AS SELECT * FROM archive")
    create_view("reports", "CREATE VIEW reports AS SELECT * FROM middle")

    # archive has no Rails model, but the readable reports view reaches it via
    # the middle view using edges taken from the actual catalog.
    refute_problems
  end

  def test_missing_intermediate_view_is_not_treated_as_nonexistent_table
    config_file(ENABLED)

    Context.create_table(:archive)
    # SQLite allows creating a view whose referenced relation does not exist.
    # The missing middle view must not be interpreted as proof that archive is
    # unused, and nothing is deleted.
    create_view("reports", "CREATE VIEW reports AS SELECT * FROM middle")

    # archive itself has no verifiable reference in the local catalog, so it is
    # still a candidate, while the unresolvable middle is reported as uncertain
    # rather than silently assumed absent.
    assert_problems(<<~OUTPUT)
      The archive table is not referenced by any Rails model or view visible in the catalog and can be dropped
      The middle table has no Rails model; its usage could not be confirmed: middle is referenced by reports but not found in the visible catalog
    OUTPUT
  end

  def test_dangling_reference_target_is_uncertain
    config_file(ENABLED)

    create_view("reports", "CREATE VIEW reports AS SELECT * FROM archive")

    # archive is not visible in the local catalog at all. Not seeing it must
    # not be turned into a drop recommendation.
    assert_problems(<<~OUTPUT)
      The archive table has no Rails model; its usage could not be confirmed: archive is referenced by reports but not found in the visible catalog
    OUTPUT
  end

  def test_dependency_cycle_is_explained_and_not_treated_as_evidence
    config_file(ENABLED)

    Context.create_table(:archive)
    create_view("cyc_a", "CREATE VIEW cyc_a AS SELECT * FROM cyc_b")
    create_view("cyc_b", "CREATE VIEW cyc_b AS SELECT * FROM cyc_a")

    # The cycle references no table, so archive remains a drop candidate; the
    # cycle itself is logged rather than silently dropped from the analysis.
    io = StringIO.new
    runner = ActiveRecordDoctor::Runner.new(
      config: load_config,
      logger: ActiveRecordDoctor::Logger::Hierarchical.new(io),
      io: io
    )
    runner.run_one(detector_name)

    assert_includes(io.string, "Dependency cycle reached")
    assert_includes(io.string, "cyc_a -> cyc_b -> cyc_a")
    assert_includes(
      io.string,
      "The archive table is not referenced by any Rails model or view visible in the catalog and can be dropped"
    )
  end

  def test_same_named_table_in_another_scope_uses_its_own_catalog
    config_file(ENABLED)

    Context.create_table(:archive)
    create_view("reports", "CREATE VIEW reports AS SELECT * FROM archive")

    secondary_context = TransientRecord.context_for(SecondaryRecord)
    secondary_context.create_table(:archive)

    begin
      # The primary archive is retained via the local view chain. The other
      # scope has its own catalog with no view, so its archive is reported
      # separately rather than inheriting the primary scope's evidence.
      assert_problems(<<~OUTPUT)
        The archive table is not referenced by any Rails model or view visible in the catalog and can be dropped
      OUTPUT
    ensure
      TransientRecord.cleanup
    end
  end

  def test_qualified_reference_with_single_visible_match_is_followed
    config_file(ENABLED)

    Context.create_table(:archive)
    create_view("reports", 'CREATE VIEW reports AS SELECT * FROM main.archive')

    refute_problems
  end

  def test_ambiguous_bare_name_is_reported_as_uncertain
    config_file(ENABLED)

    # Two physical tables share the bare name "archive" via an attached schema.
    # The catalog cannot tell which one the view reads, so it may not be
    # declared droppable.
    Context.create_table(:archive)
    ActiveRecord::Base.connection.execute("ATTACH DATABASE ':memory:' AS other_schema")
    ActiveRecord::Base.connection.execute("CREATE TABLE other_schema.archive (id INTEGER PRIMARY KEY)")
    create_view("reports", "CREATE VIEW reports AS SELECT * FROM archive")

    output = run_capture
    assert_includes(output, "The archive table has no Rails model; its usage could not be confirmed")
    assert_includes(output, "matches more than one relation")
    refute_includes(output, "can be dropped")
  ensure
    ActiveRecord::Base.connection.execute("DETACH DATABASE other_schema") rescue nil
  end

  def test_unreadable_view_definition_makes_tables_uncertain
    config_file(ENABLED)

    Context.create_table(:archive)
    create_view("reports", "CREATE VIEW reports AS SELECT * FROM archive")

    connection = ActiveRecord::Base.connection
    connection.stub(:select_rows, ->(*) { raise ActiveRecord::StatementInvalid.new("permission denied") }) do
      output = run_capture
      assert_includes(
        output,
        "The archive table has no Rails model; its usage could not be confirmed"
      )
      assert_includes(output, "view reports definition is not readable")
      refute_includes(output, "can be dropped")
    end
  end

  def test_config_ignore_tables
    config_file(<<~CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :unused_tables,
          enabled: true,
          ignore_tables: ["users"]
      end
    CONFIG

    Context.create_table(:users)

    refute_problems
  end

  def test_global_ignore_tables
    config_file(<<~CONFIG)
      ActiveRecordDoctor.configure do |config|
        config.detector :unused_tables, enabled: true
        config.global :ignore_tables, ["users"]
      end
    CONFIG

    Context.create_table(:users)

    refute_problems
  end

  private

  def create_view(name, sql)
    ActiveRecord::Base.connection.execute(sql)
    @views << name
  end

  def run_capture
    io = StringIO.new
    runner = ActiveRecordDoctor::Runner.new(
      config: load_config,
      logger: ActiveRecordDoctor::Logger::Dummy.new,
      io: io
    )
    runner.run_one(detector_name)
    io.string
  end
end
