# frozen_string_literal: true

require "tmpdir"

RSpec.describe ROM::SQL::Migration::Migrator, "dialect-scoped migrations" do
  subject(:migrator) { described_class.new(db, path: Pathname(dir), **options) }

  let(:db) { Sequel.sqlite }
  let(:options) { EMPTY_HASH }
  let(:dir) { @dir }

  let(:scoped_migration) do
    <<~RUBY
      ROM::SQL.migration do
        change do
          create_table :widgets do
            primary_key :id
            column :name, String
          end
        end

        dialect(:postgres, :sqlite) do
          up { run "CREATE TABLE shared_extra (id INTEGER PRIMARY KEY)" }
          down { run "DROP TABLE shared_extra" }
        end

        dialect(:postgres) do
          up { run "CREATE TABLE pg_only (id INTEGER PRIMARY KEY)" }
          down { run "DROP TABLE pg_only" }
        end

        dialect(:sqlite, gate: :experimental) do
          up { run "CREATE TABLE gated_sqlite (id INTEGER PRIMARY KEY)" }
          down { run "DROP TABLE gated_sqlite" }
        end
      end
    RUBY
  end

  around do |example|
    Dir.mktmpdir("rom-scoped-migrations") do |path|
      @dir = path
      example.run
    end
  end

  def write_migration(version, name, content)
    File.write(File.join(dir, "#{version}_#{name}.rb"), content)
  end

  def step_records(filename = nil)
    dataset = db[:rom_schema_migration_steps]
    dataset = dataset.where(filename: filename) unless filename.nil?
    dataset.order(:position).all
  end

  describe "#plan and #run" do
    before { write_migration(20260101000001, "scoped", scoped_migration) }

    it "selects shared and matching dialect steps, skipping other dialects and closed gates" do
      plan = migrator.plan

      expect(plan.map { |entry| entry.step.scope }).to eql(["shared", "postgres+sqlite#1"])
      expect(plan.map(&:direction)).to all(eq(:up))
    end

    it "includes a gated step when its switch is enabled" do
      enabled = described_class.new(db, path: Pathname(dir), gates: { experimental: true })

      expect(enabled.plan.map { |entry| entry.step.scope }).to eql(
        ["shared", "postgres+sqlite#1", "sqlite:experimental#1"]
      )
    end

    it "runs exactly the entries returned by the plan" do
      plan = migrator.plan

      executed = migrator.run

      expect(executed.map(&:to_h)).to eql(plan.map(&:to_h))
      expect(db.table_exists?(:widgets)).to be(true)
      expect(db.table_exists?(:shared_extra)).to be(true)
      expect(db.table_exists?(:pg_only)).to be(false)
      expect(db.table_exists?(:gated_sqlite)).to be(false)
    end

    it "records applied steps but never the skipped branches" do
      migrator.run

      expect(step_records.map { |row| row[:scope] }).to eql(["shared", "postgres+sqlite#1"])
      expect(db[:schema_migrations].count).to be(1)
    end
  end

  describe "selection against a local stand-in for another dialect" do
    let(:stand_in) do
      Class.new do
        def database_type = :postgres
      end.new
    end

    it "picks postgres-only branches and never the sqlite-gated branch" do
      migration = ROM::SQL::Migration::ScopedMigration.create do
        dialect(:postgres) do
          up {}
          down {}
        end

        dialect(:sqlite, gate: :experimental) do
          up {}
          down {}
        end
      end

      expect(migration.plan(stand_in).map { |entry| entry.step.scope }).to eql(["postgres#1"])
    end

    it "evaluates the paired blocks through the stand-in without a real server" do
      calls = []
      fake_db = Object.new
      fake_db.define_singleton_method(:database_type) { :postgres }
      fake_db.define_singleton_method(:run) { |sql| calls << sql }

      migration = ROM::SQL::Migration::ScopedMigration.create do
        dialect(:postgres) do
          up { run "SELECT 'pg branch'" }
          down { run "SELECT 'pg rollback'" }
        end
      end

      migration.apply(fake_db, :up)
      migration.apply(fake_db, :down)

      expect(calls).to eql(["SELECT 'pg branch'", "SELECT 'pg rollback'"])
    end
  end

  describe "rollback after changing the selection configuration" do
    before { write_migration(20260101000001, "scoped", scoped_migration) }

    it "reverses only the originally applied scope from a new, reconfigured migrator" do
      migrator.run

      rollback_migrator = described_class.new(
        db,
        path: Pathname(dir),
        gates: { experimental: true }
      )

      down_plan = rollback_migrator.plan(target: 0)

      expect(down_plan.map { |entry| entry.step.scope }).to eql(["shared", "postgres+sqlite#1"])
      expect(down_plan.map(&:direction)).to all(eq(:down))
      expect(down_plan.map { |entry| entry.step.scope }).not_to include("sqlite:experimental#1")

      rollback_migrator.run(target: 0)

      expect(db.table_exists?(:widgets)).to be(false)
      expect(db.table_exists?(:shared_extra)).to be(false)
      expect(db.table_exists?(:gated_sqlite)).to be(false)
      expect(db[:rom_schema_migration_steps].count).to be(0)
      expect(db[:schema_migrations].count).to be(0)
    end
  end

  describe "a failing optional step" do
    let(:first_migration) do
      <<~RUBY
        ROM::SQL.migration do
          change do
            create_table :widgets do
              primary_key :id
            end
          end
        end
      RUBY
    end

    let(:failing_migration) do
      <<~RUBY
        ROM::SQL.migration do
          change do
            create_table :solid do
              primary_key :id
            end
          end

          dialect(:sqlite, gate: :experimental) do
            up { run "THIS STATEMENT IS NOT VALID SQL" }
            down { run "DROP TABLE solid" }
          end
        end
      RUBY
    end

    before do
      write_migration(20260101000001, "widgets", first_migration)
      write_migration(20260101000002, "failing", failing_migration)
    end

    it "leaves no success record and retries from the continuable position" do
      failing_migrator = described_class.new(
        db,
        path: Pathname(dir),
        gates: { experimental: true }
      )

      expect { failing_migrator.run }.to raise_error(Sequel::DatabaseError)

      expect(db[:schema_migrations].where(filename: "20260101000002_failing.rb")).to be_empty
      expect(step_records("20260101000002_failing.rb")).to be_empty
      expect(db.table_exists?(:solid)).to be(false)

      # The previously applied migration stays in place.
      expect(db[:schema_migrations].count).to be(1)
      expect(db.table_exists?(:widgets)).to be(true)

      retry_migrator = described_class.new(db, path: Pathname(dir))

      expect(retry_migrator.plan.map(&:filename)).to eql(["20260101000002_failing.rb"])

      retry_migrator.run

      expect(db.table_exists?(:solid)).to be(true)
      expect(db.table_exists?(:gated_sqlite)).to be(false)
      expect(db[:schema_migrations].count).to be(2)
      expect(step_records("20260101000002_failing.rb").map { |row| row[:scope] }).to eql(["shared"])
    end
  end

  describe "legacy unconditional migrations" do
    let(:legacy_migration) do
      <<~RUBY
        ROM::SQL.migration do
          up do
            create_table :legacies do
              primary_key :id
            end
          end

          down do
            drop_table :legacies
          end
        end
      RUBY
    end

    before { write_migration(20260101000001, "legacy", legacy_migration) }

    it "migrates up and rolls back down" do
      expect(migrator.plan.map { |entry| entry.step.scope }).to eql(["shared"])

      migrator.run
      expect(db.table_exists?(:legacies)).to be(true)

      described_class.new(db, path: Pathname(dir)).run(target: 0)
      expect(db.table_exists?(:legacies)).to be(false)
      expect(db[:schema_migrations].count).to be(0)
    end
  end

  describe "dialect block pairing" do
    it "requires a down block" do
      expect {
        ROM::SQL::Migration::ScopedMigration.create do
          dialect(:sqlite) { up {} }
        end
      }.to raise_error(ROM::SQL::MigrationScopeError, /missing a `down`/)
    end

    it "requires an up block" do
      expect {
        ROM::SQL::Migration::ScopedMigration.create do
          dialect(:sqlite) { down {} }
        end
      }.to raise_error(ROM::SQL::MigrationScopeError, /missing an `up`/)
    end

    it "rejects a dialect block without a dialect" do
      expect {
        ROM::SQL::Migration::ScopedMigration.create do
          dialect do
            up {}
            down {}
          end
        end
      }.to raise_error(ROM::SQL::MigrationScopeError, /at least one dialect/)
    end
  end
end
